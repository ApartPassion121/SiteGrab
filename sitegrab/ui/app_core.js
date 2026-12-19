const TOKEN = {{token}};
const $ = (id) => document.getElementById(id);
let running = false;
let paused = false;
let timer = null;
let elapsedTimer = null;
let lastSeq = 0;
let recentRequest = 0;
let recentReturnFocus = false;
let lastStarted = null;
let lastResult = null;
let lastDiscovery = null;
let lastChangeReport = null;
let jobStartedAt = 0;

function fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return Math.round(n) + " B";
  const units = ["KB", "MB", "GB", "TB"];
  let value = n / 1024, index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index++; }
  return value.toFixed(1) + " " + units[index];
}

function fmtTime(seconds) {
  seconds = Number(seconds) || 0;
  if (seconds < 60) return seconds.toFixed(1) + " s";
  const minutes = Math.floor(seconds / 60);
  return minutes + " min " + Math.round(seconds % 60) + " s";
}

function fmtElapsed(seconds) {
  seconds = Math.max(0, Math.round(Number(seconds) || 0));
  if (seconds < 60) return seconds + " s";
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return minutes + " min " + (rest < 10 ? "0" : "") + rest + " s";
}

function fmtDate(seconds) {
  const value = Number(seconds) || 0;
  if (!value) return "Unknown";
  const date = new Date(value * 1000);
  if (Number.isNaN(date.getTime())) return "Unknown";
  return date.toLocaleDateString(undefined, {day: "numeric", month: "long", year: "numeric"});
}

function fmtDateShort(seconds) {
  const value = Number(seconds) || 0;
  if (!value) return "";
  const date = new Date(value * 1000);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleDateString(undefined, {day: "numeric", month: "long"});
}

async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: {"Content-Type": "application/json", "X-SiteGrab": TOKEN},
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  let data = {};
  try { data = await response.json(); } catch (err) { data = {}; }
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

function showView(name, moveFocus) {
  const views = ["home", "library", "site", "settings"];
  views.forEach((view) => {
    const el = $("view-" + view);
    if (el) el.classList.toggle("active", view === name);
  });
  const nav = {home: "nav-home", library: "nav-library", site: "nav-library", settings: "nav-settings"};
  ["nav-home", "nav-library", "nav-settings"].forEach((id) => {
    const button = $(id);
    if (!button) return;
    const active = id === nav[name];
    button.classList.toggle("active", active);
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  if (moveFocus) {
    const main = $("main");
    if (main) main.focus({preventScroll: true});
    if (window.scrollTo) window.scrollTo(0, 0);
  }
}

function setState(text) { $("job-state").textContent = text; }
function setStage(text) { $("job-stage").textContent = text; }
function setActivity(text) { $("job-activity").textContent = text || ""; }

function setBusy(busy) {
  $("go").disabled = false;
  $("url").disabled = false;
  $("queue-add").disabled = false;
  $("stop").classList.toggle("hidden", !busy);
  $("stop").disabled = false;
  $("pause").classList.add("hidden");
  $("resume").classList.add("hidden");
}

function stopElapsedTimer() {
  if (elapsedTimer) clearInterval(elapsedTimer);
  elapsedTimer = null;
}

function startElapsedTimer() {
  if (elapsedTimer) clearInterval(elapsedTimer);
  elapsedTimer = setInterval(() => {
    if (!running || !jobStartedAt) return;
    $("job-elapsed").textContent = fmtElapsed(Date.now() / 1000 - jobStartedAt);
  }, 500);
}

function updateElapsed(status) {
  if (!status || !status.started) {
    jobStartedAt = 0;
    $("job-elapsed").textContent = "0 s";
    return;
  }
  jobStartedAt = Number(status.started) || 0;
  if (status.running) {
    $("job-elapsed").textContent = fmtElapsed(Date.now() / 1000 - jobStartedAt);
  } else if (status.finished) {
    $("job-elapsed").textContent = fmtElapsed(Number(status.finished) - jobStartedAt);
  } else {
    $("job-elapsed").textContent = fmtElapsed(Date.now() / 1000 - jobStartedAt);
  }
}

function appendLogs(entries) {
  if (!entries || !entries.length) return;
  const log = $("log");
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  let added = false;
  let latest = "";
  for (const entry of entries) {
    if (entry.seq <= lastSeq) continue;
    lastSeq = entry.seq;
    const line = document.createElement("div");
    line.className = entry.level === "error" ? "err"
      : entry.level === "warn" ? "warn"
      : entry.level === "file" ? "file" : "";
    line.textContent = entry.time + "  " + entry.message;
    log.appendChild(line);
    added = true;
    if (entry.message) latest = entry.message;
    while (log.childElementCount > 600) log.removeChild(log.firstChild);
  }
  if (latest) setActivity("Current activity: " + latest);
  if (added && atBottom) log.scrollTop = log.scrollHeight;
}

function renderQueue(items, status) {
  const card = $("queue-card");
  const list = $("queue-list");
  list.textContent = "";
  const queue = items || [];
  if (!queue.length) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  $("queue-count").textContent = queue.length === 1 ? "1 waiting" : queue.length + " waiting";
  queue.forEach((item, index) => {
    const row = document.createElement("li");
    const position = document.createElement("span");
    position.className = "queue-pos";
    position.textContent = "Position " + (index + 1) + " of " + queue.length;
    row.appendChild(position);
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = item.url;
    row.appendChild(name);
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = status && !status.running && !status.paused && index === 0 ? "Next" : "Waiting";
    row.appendChild(badge);
    const actions = document.createElement("span");
    actions.className = "actions";
    const remove = document.createElement("button");
    remove.className = "ghost small-btn";
    remove.type = "button";
    remove.textContent = "Remove";
    remove.setAttribute("aria-label", "Remove queued address " + item.url);
    remove.addEventListener("click", () => removeQueued(item.id));
    actions.appendChild(remove);
    row.appendChild(actions);
    list.appendChild(row);
  });
  const idle = !status.running && !status.paused;
  $("queue-start").classList.toggle("hidden", !idle);
  $("queue-start").disabled = !idle;
  $("queue-clear").classList.toggle("hidden", !queue.length);
}

function applyStatus(status) {
  running = status.running;
  paused = !!status.paused;
  if (status.started && status.started !== lastStarted) {
    lastStarted = status.started;
    jobStartedAt = Number(status.started) || 0;
    lastSeq = 0;
    $("log").textContent = "";
    $("result").classList.add("hidden");
  }
  const shownUrl = status.url || status.paused_url || "";
  if (shownUrl) {
    $("job").classList.remove("hidden");
    $("job-url").textContent = shownUrl;
  }
  const counts = status.counts || {};
  $("s-pages").textContent = counts.pages || 0;
  $("s-files").textContent = counts.files || 0;
  $("s-size").textContent = fmtBytes(counts.bytes);
  $("s-errors").textContent = counts.errors || 0;
  updateElapsed(status);
  appendLogs(status.log);
  renderQueue(status.queue || [], status);
  if (status.running) {
    $("job").classList.remove("hidden");
    setBusy(true);
    if (status.pausing) {
      setStage("Preparing the copy");
      setState("Pausing…");
      setActivity("Pausing the download. Saved files stay in the folder.");
    } else if (status.stopping) {
      setStage("Preparing the copy");
      setState("Stopping…");
      setActivity("Stopping the download and keeping saved files.");
    } else if (status.action === "discover") {
      setStage("Finding pages");
      setState("Finding pages…");
      if (!document.querySelector("#job-activity").textContent.startsWith("Current activity:")) {
        setActivity("Finding pages to save. No files are saved yet.");
      }
    } else {
      setStage("Downloading");
      setState("Downloading…");
      $("pause").classList.remove("hidden");
      $("pause").disabled = false;
      if (!document.querySelector("#job-activity").textContent.startsWith("Current activity:")) {
        setActivity("Downloading pages and saving files.");
      }
    }
    $("bar").className = "bar";
    startElapsedTimer();
    return;
  }
  stopElapsedTimer();
  if (status.paused) {
    $("job").classList.remove("hidden");
    setBusy(true);
    $("resume").classList.remove("hidden");
    $("resume").disabled = false;
    setStage("Paused");
    setState("Paused. Press Resume to continue.");
    setActivity("Download paused. Press Resume to continue.");
    $("bar").className = "bar paused";
    return;
  }
  if (status.discovery) {
    setBusy(false);
    setStage("Finding pages");
    showPicker(status.discovery);
  } else if (status.result) {
    finish(status.result);
  } else if (status.error) {
    setBusy(false);
    setStage("Downloading");
    setState("Error: " + status.error);
    setActivity("Stopped with an error: " + status.error);
    $("bar").className = "bar error";
  } else if ((status.queue || []).length) {
    setBusy(false);
    setState("Ready. Press Start queue.");
  } else if ($("job-state").textContent.indexOf("Ready. Press Start queue.") === 0) {
    setState("Ready.");
    $("bar").className = "bar";
  }
}

function missingText(count) {
  return count === 1 ? "1 link from an earlier run is still missing."
    : count + " links from an earlier run are still missing.";
}

function skipReport(result) {
  if (result && typeof result.skip_report === "string") return result.skip_report;
  const reasons = (result && result.skip_reasons) || {};
  const keys = Object.keys(reasons);
  let total = 0;
  const parts = [];
  if (keys.length) {
    keys.forEach((key) => {
      const count = Number(reasons[key]) || 0;
      if (count > 0) { total += count; parts.push(count + " " + key); }
    });
  } else {
    const robots = Number(result.robots_skipped) || 0;
    const browser = Number(result.skipped) || 0;
    if (robots > 0) { total += robots; parts.push(robots + " blocked by robots.txt"); }
    if (browser > 0) { total += browser; parts.push(browser + " blocked by a browser check"); }
  }
  return total > 0 ? "Skipped " + total + ": " + parts.join("; ") + "." : "Skipped 0.";
}

function finish(result) {
  stopElapsedTimer();
  lastResult = result;
  lastDiscovery = null;
  lastChangeReport = null;
  setBusy(false);
  $("picker").classList.add("hidden");
  if ($("form")) $("form").classList.remove("hidden");
  const alreadySaved = !!result.already_saved;
  const ok = result.pages > 0 || result.files > 0 || alreadySaved;
  $("bar").className = ok ? "bar done" : "bar error";
  setStage("Preparing the copy");
  setState(alreadySaved ? "Up to date."
    : result.stopped ? "Stopped. Part of the site is saved."
    : ok ? "Download complete." : "No files were saved.");
  if (result.seconds !== undefined) $("job-elapsed").textContent = fmtElapsed(result.seconds);
  setActivity(alreadySaved ? "Checked the saved copy. Nothing changed."
    : ok ? "Finished. The saved copy is ready." : "Finished. No files were saved.");
  let savedText;
  if (alreadySaved) {
    savedText = "Up to date. Checked " + (result.unchanged || 0)
      + " files, and none changed. To download new copies, select "
      + "\"Replace files that are already saved\" and start again. "
      + "Use Open site to read the saved copy.";
  } else if (!result.files) {
    savedText = "No files were saved. Check the address and the log.";
  } else {
    const pages = result.pages === 1 ? "1 page" : result.pages + " pages";
    const files = result.files === 1 ? "1 file" : result.files + " files";
    savedText = result.pages > 0
      ? "Saved " + files + ", including " + pages + " (" + fmtBytes(result.bytes) + ") in " + fmtTime(result.seconds) + "."
      : "Saved " + files + " (" + fmtBytes(result.bytes) + ") in " + fmtTime(result.seconds) + ".";
  }
  const lines = [];
  if (alreadySaved) {
    lines.push(savedText);
    lines.push("Some features may still need the original website.");
  } else if (!result.files) {
    lines.push(savedText);
  } else {
    lines.push(result.stopped
      ? "Some features may still need the original website."
      : "Download complete. Some features may still need the original website.");
    lines.push(savedText);
  }
  if (result.render_mode_label) {
    lines.push("Mode used: " + result.render_mode_label + ".");
  }
  const failed = Array.isArray(result.error_messages) ? result.error_messages : [];
  if (result.errors) {
    lines.push("");
    lines.push("Failed files (" + result.errors + "):");
    failed.slice(0, 6).forEach((message) => lines.push("  - " + message));
    const failedMore = result.errors - Math.min(6, failed.length);
    if (failedMore > 0) lines.push("  ... and " + failedMore + " more. See the log.");
  }
  if (result.missing) {
    lines.push("");
    lines.push(missingText(result.missing));
  }
  const skipped = Array.isArray(result.skipped_messages) ? result.skipped_messages : [];
  lines.push("");
  lines.push(skipReport(result));
  if (skipped.length) {
    skipped.slice(0, 6).forEach((message) => lines.push("  - " + message));
    const skippedTotal = Number(result.skipped_total) || skipped.length;
    const skippedMore = skippedTotal - Math.min(6, skipped.length);
    if (skippedMore > 0) lines.push("  ... and " + skippedMore + " more.");
  }
  if (ok) {
    const check = result.live_check || {};
    const live = Array.isArray(check.live_requests) ? check.live_requests : [];
    lines.push("");
    if (check.reason) lines.push("Folder check: " + check.reason);
    if (live.length) {
      lines.push("Possible live requests found by the folder check:");
      live.slice(0, 6).forEach((item) => lines.push("  - " + item));
    } else {
      lines.push("The folder check found no live requests in the saved files.");
    }
    lines.push(check.hint || "The folder check is a hint. It reads saved files only and cannot find every request that a script builds while it runs.");
  }
  const change = result.change_report || null;
  const changeButton = $("open-change-report");
  const changeReady = !!(change && change.available && change.from && change.to
    && change.from.id && change.to.id && result.site_key);
  if (changeReady) {
    lastChangeReport = {site: result.site_key, from: change.from.id, to: change.to.id};
    lines.push("");
    lines.push("Change report: " + changeSummarySentence(change));
  }
  $("result-text").textContent = lines.join("\n");
  $("open-site").disabled = !result.start_file;
  if (changeButton) {
    changeButton.classList.toggle("hidden", !changeReady);
    changeButton.disabled = !changeReady;
  }
  $("result").classList.remove("hidden");
  $("queue-message").textContent = "";
  loadRecent();
  if (typeof loadServers === "function") loadServers();
}

async function poll() {
  clearTimeout(timer);
  try {
    const status = await api("/api/status");
    applyStatus(status);
    if (status.running) timer = setTimeout(poll, 650);
  } catch (err) {
    stopElapsedTimer();
    setBusy(false);
    setState("Cannot reach the local SiteGrab server.");
  }
}

function startPolling() {
  clearTimeout(timer);
  poll();
}
