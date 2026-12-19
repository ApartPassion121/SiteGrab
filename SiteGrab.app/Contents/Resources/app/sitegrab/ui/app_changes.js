function snapshotDateLabel(item) {
  const created = Number(item && item.created) || 0;
  if (!created) return (item && item.date) || "Unknown date";
  const date = new Date(created * 1000);
  if (Number.isNaN(date.getTime())) return (item && item.date) || "Unknown date";
  return date.toLocaleDateString(undefined, {day: "numeric", month: "short", year: "numeric"})
    + ", " + date.toLocaleTimeString(undefined, {hour: "numeric", minute: "2-digit", second: "2-digit"});
}

function changeSummarySentence(report) {
  const summary = (report && report.summary) || {};
  const from = snapshotDateLabel(report && report.from);
  const to = snapshotDateLabel(report && report.to);
  const added = Number(summary.added) || 0;
  const removed = Number(summary.removed) || 0;
  const changed = Number(summary.changed) || 0;
  const parts = [];
  if (added) parts.push(added + (added === 1 ? " page added" : " pages added"));
  if (removed) parts.push(removed + (removed === 1 ? " page removed" : " pages removed"));
  if (changed) parts.push(changed + (changed === 1 ? " page changed" : " pages changed"));
  if (!parts.length) return "No text changes from " + from + " to " + to + ".";
  return "From " + from + " to " + to + ": " + parts.join(", ") + ".";
}

function changeCardSummary(site) {
  const snap = (site && site.snapshots) || {};
  const enabled = snap.enabled !== false;
  const items = Array.isArray(snap.items) ? snap.items : [];
  const report = snap.report || null;
  const count = items.length || Number(snap.count) || 0;
  if (!report) {
    if (!count) {
      return enabled
        ? "No snapshots yet. The next update saves the first one."
        : "Snapshots are off for this site.";
    }
    if (count === 1) {
      return "One snapshot saved (" + snapshotDateLabel(items[0])
        + "). The next update adds a second date to compare.";
    }
    return "Choose two saved dates, then press Open report.";
  }
  const text = changeSummarySentence(report);
  return enabled ? text : "Snapshots are off. " + text;
}

function buildChangeCard(site) {
  const snap = (site && site.snapshots) || {};
  const enabled = snap.enabled !== false;
  const items = Array.isArray(snap.items) ? snap.items.slice() : [];
  items.sort((a, b) => (Number(a.created) || 0) - (Number(b.created) || 0));
  const count = items.length || Number(snap.count) || 0;
  const report = snap.report || null;
  const card = document.createElement("section");
  card.className = "change-card";
  card.dataset.site = site.name;
  card.setAttribute("aria-label", "Change report for " + site.name);

  const head = document.createElement("div");
  head.className = "change-head";
  const heading = document.createElement("h3");
  heading.textContent = "Change report";
  head.appendChild(heading);
  const badge = document.createElement("span");
  badge.className = "badge" + (enabled ? " on" : "");
  badge.textContent = enabled ? "Snapshots on" : "Snapshots off";
  head.appendChild(badge);
  card.appendChild(head);

  const summary = document.createElement("p");
  summary.className = "change-summary";
  summary.textContent = changeCardSummary(site);
  card.appendChild(summary);

  const controls = document.createElement("div");
  controls.className = "change-controls";
  let fromSelect = null;
  let toSelect = null;
  let openButton = null;
  if (items.length >= 2) {
    const dates = document.createElement("div");
    dates.className = "change-dates";
    const makeDate = (role, labelText, fallbackIndex) => {
      const label = document.createElement("label");
      label.textContent = labelText;
      const select = document.createElement("select");
      select.dataset.role = role;
      select.setAttribute("aria-label", (role === "from" ? "From" : "To")
        + " date for " + site.name);
      items.forEach((item) => {
        const option = document.createElement("option");
        option.value = item.id;
        option.textContent = snapshotDateLabel(item);
        select.appendChild(option);
      });
      let wanted = items[fallbackIndex] && items[fallbackIndex].id;
      const reportDate = report && report[role];
      if (reportDate && reportDate.id
          && items.some((item) => item.id === reportDate.id)) {
        wanted = reportDate.id;
      }
      select.value = wanted || items[fallbackIndex].id;
      label.appendChild(select);
      dates.appendChild(label);
      return select;
    };
    fromSelect = makeDate("from", "From", items.length - 2);
    toSelect = makeDate("to", "To", items.length - 1);
    controls.appendChild(dates);
  }
  openButton = document.createElement("button");
  openButton.className = "primary small-btn";
  openButton.type = "button";
  openButton.dataset.role = "open";
  openButton.textContent = "Open report";
  openButton.setAttribute("aria-label", "Open change report for " + site.name);
  openButton.disabled = items.length < 2;
  if (items.length < 2) {
    openButton.title = "Two saved dates are needed for a report.";
  }
  controls.appendChild(openButton);

  const deleteButton = document.createElement("button");
  deleteButton.className = "ghost small-btn danger";
  deleteButton.type = "button";
  deleteButton.dataset.role = "delete";
  deleteButton.textContent = "Delete snapshots";
  deleteButton.setAttribute("aria-label", "Delete snapshots for " + site.name);
  deleteButton.disabled = !count && !(Number(snap.size) > 0);
  controls.appendChild(deleteButton);
  card.appendChild(controls);

  const toggleLabel = document.createElement("label");
  toggleLabel.className = "check change-toggle";
  const toggle = document.createElement("input");
  toggle.type = "checkbox";
  toggle.dataset.role = "enabled";
  toggle.checked = enabled;
  toggle.setAttribute("aria-label", "Keep text snapshots for " + site.name);
  toggleLabel.appendChild(toggle);
  toggleLabel.appendChild(document.createTextNode(" Keep text snapshots"));
  card.appendChild(toggleLabel);

  const note = document.createElement("p");
  note.className = "hint change-note";
  const limit = Number(snap.limit) || 5;
  const maxBytes = Number(snap.max_bytes) || 16 * 1024 * 1024;
  let noteText = "Last " + limit + " compressed text snapshots, up to "
    + fmtBytes(maxBytes) + ". Page text only; ads and dates can show changes.";
  if (!enabled) noteText = "Snapshots are off, so updates do not add new ones. " + noteText;
  if (count > 0) {
    noteText += " " + count + (count === 1 ? " snapshot uses " : " snapshots use ")
      + fmtBytes(Number(snap.size) || 0) + ".";
  }
  note.textContent = noteText;
  card.appendChild(note);

  const message = document.createElement("p");
  message.className = "hint change-message";
  message.setAttribute("role", "status");
  card.appendChild(message);

  function validateDates() {
    if (!fromSelect || !toSelect) return true;
    const fromItem = items.find((item) => item.id === fromSelect.value);
    const toItem = items.find((item) => item.id === toSelect.value);
    let problem = "";
    if (!fromItem || !toItem) problem = "Choose two saved dates to compare.";
    else if (fromItem.id === toItem.id) problem = "Choose two different saved dates.";
    else if ((Number(fromItem.created) || 0) > (Number(toItem.created) || 0)) {
      problem = "Choose an earlier date in From, or a later date in To.";
    }
    openButton.disabled = !!problem;
    if (problem) {
      message.textContent = problem;
      message.style.color = "var(--muted)";
      message.dataset.invalid = "1";
    } else if (message.dataset.invalid === "1") {
      message.textContent = "";
      message.dataset.invalid = "";
    }
    return !problem;
  }

  if (fromSelect && toSelect) {
    fromSelect.addEventListener("change", validateDates);
    toSelect.addEventListener("change", validateDates);
    validateDates();
  }

  openButton.addEventListener("click", () => {
    if (items.length < 2) return;
    if (!validateDates()) return;
    openChangeReport(site, fromSelect.value, toSelect.value);
  });

  deleteButton.addEventListener("click", async () => {
    const label = count === 1 ? "1 text snapshot" : count + " text snapshots";
    const text = "Delete " + label + " for \"" + site.name + "\"? "
      + "This removes the change history for this site. It cannot be undone.";
    if (!confirm(text)) return;
    deleteButton.disabled = true;
    toggle.disabled = true;
    openButton.disabled = true;
    message.dataset.invalid = "";
    message.style.color = "";
    message.textContent = "Deleting snapshots…";
    try {
      const data = await api("/api/recent/snapshots/delete", {name: site.name});
      applySiteSnapshotChange(site.name, data);
      focusChangeControl(site.name, "enabled");
    } catch (err) {
      toggle.disabled = false;
      validateDates();
      message.dataset.invalid = "";
      message.style.color = "var(--err)";
      message.textContent = err.message;
    }
  });

  toggle.addEventListener("change", async () => {
    const wanted = toggle.checked;
    toggle.disabled = true;
    message.dataset.invalid = "";
    message.style.color = "";
    message.textContent = wanted ? "Turning snapshots on…" : "Turning snapshots off…";
    try {
      const data = await api("/api/recent/snapshots/toggle", {
        name: site.name, enabled: wanted,
      });
      applySiteSnapshotChange(site.name, data);
      focusChangeControl(site.name, "enabled");
    } catch (err) {
      toggle.checked = !wanted;
      toggle.disabled = false;
      message.style.color = "var(--err)";
      message.textContent = err.message;
    }
  });

  return card;
}

function focusChangeControl(name, role) {
  const library = $("view-library");
  const root = library && library.classList.contains("active")
    ? $("recent") : $("site-changes");
  if (!root) return;
  const cards = root.querySelectorAll(".change-card");
  for (const card of cards) {
    if (card.dataset.site !== name) continue;
    const control = card.querySelector('[data-role="' + role + '"]');
    if (control && !control.disabled) {
      control.focus();
      break;
    }
  }
}

function applySiteSnapshotChange(name, data) {
  const fresh = data && data.site && data.site.name ? data.site : null;
  const snapshots = data && data.snapshots ? data.snapshots : null;
  const index = librarySites.findIndex((item) => item.name === name);
  if (fresh) {
    if (index >= 0) librarySites[index] = fresh;
    else librarySites.push(fresh);
  } else if (snapshots && index >= 0) {
    librarySites[index].snapshots = snapshots;
  }
  if (settingsSite && settingsSite.name === name) {
    if (fresh) settingsSite = fresh;
    else if (snapshots) settingsSite.snapshots = snapshots;
    updateSiteOverview(settingsSite);
    refreshSiteStatus();
    renderSettingsChangeCard(settingsSite);
  }
  renderLibrary();
}

function appendSiteChangeCard(row, site) {
  if (!row || !site) return;
  const holder = document.createElement("div");
  holder.className = "site-change";
  holder.appendChild(buildChangeCard(site));
  row.appendChild(holder);
}

function renderSettingsChangeCard(site) {
  const host = $("site-changes");
  if (!host) return;
  host.textContent = "";
  if (!site) {
    host.classList.add("hidden");
    return;
  }
  host.classList.remove("hidden");
  host.appendChild(buildChangeCard(site));
}

function changeReportURL(site, from, to) {
  const params = new URLSearchParams();
  params.set("site", site.name);
  params.set("from", from);
  params.set("to", to);
  params.set("key", TOKEN);
  const theme = document.documentElement.getAttribute("data-theme");
  if (theme === "light" || theme === "dark") params.set("theme", theme);
  return "/report?" + params.toString();
}

function openChangeReport(site, from, to) {
  if (!site || !site.name || !from || !to) return;
  const url = changeReportURL(site, from, to);
  const bridge = window.webkit && window.webkit.messageHandlers
    && window.webkit.messageHandlers.sitegrab;
  if (bridge) {
    bridge.postMessage({command: "open-report", url: url});
    return;
  }
  const opened = window.open(url, "_blank");
  if (opened) {
    try { opened.opener = null; } catch (err) { /* the new tab stays separate */ }
  }
}

const jobChangeButton = $("open-change-report");
if (jobChangeButton) {
  jobChangeButton.addEventListener("click", () => {
    if (!lastChangeReport) return;
    openChangeReport({name: lastChangeReport.site},
      lastChangeReport.from, lastChangeReport.to);
  });
}
