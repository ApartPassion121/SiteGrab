function formPayload() {
  return {
    url: $("url").value.trim(),
    depth: Number($("depth").value || 0),
    pages: Number($("pages").value || 500),
    threads: Number($("threads").value || 8),
    wait: Number($("wait").value || 0),
    external: $("external").checked,
    overwrite: $("overwrite").checked,
    sitemap: $("sitemap").checked,
    ignore_robots: $("ignore-robots").checked,
    user_agent: $("user-agent").value,
    render_js: $("render").checked,
    render_scroll: $("render-scroll").checked,
    cookies: $("cookies").value,
    include: $("include").value,
    exclude: $("exclude").value
  };
}

function resetJobView(url) {
  clearTimeout(timer);
  stopElapsedTimer();
  lastSeq = 0;
  lastResult = null;
  lastStarted = null;
  jobStartedAt = 0;
  $("job").classList.remove("hidden");
  $("pause").classList.add("hidden");
  $("resume").classList.add("hidden");
  $("result").classList.add("hidden");
  $("log").textContent = "";
  $("log-details").open = false;
  $("bar").className = "bar";
  $("job-url").textContent = url;
  $("s-pages").textContent = "0";
  $("s-files").textContent = "0";
  $("s-size").textContent = "0 B";
  $("s-errors").textContent = "0";
  $("job-elapsed").textContent = "0 s";
  setStage("Finding pages");
  setActivity("Finding pages to save. No files are saved yet.");
  setState("Starting…");
}

function setPickerOpen(open) {
  if (open) {
    $("form").classList.add("hidden");
    $("job").classList.add("hidden");
    $("picker").classList.remove("hidden");
  } else {
    $("picker").classList.add("hidden");
    $("form").classList.remove("hidden");
  }
}

function pickerInputs() {
  return Array.from(document.querySelectorAll("#picker-groups input.page-check"));
}

function updatePickerCount() {
  const inputs = pickerInputs();
  const total = inputs.length;
  const chosen = inputs.filter((input) => input.checked).length;
  document.querySelectorAll("#picker-groups input.section-check").forEach((box) => {
    const section = box.dataset.section || "";
    const items = inputs.filter((input) => input.dataset.section === section);
    const on = items.filter((input) => input.checked).length;
    box.checked = items.length > 0 && on === items.length;
    box.indeterminate = on > 0 && on < items.length;
  });
  const allBox = $("picker-all");
  if (allBox) {
    allBox.checked = total > 0 && chosen === total;
    allBox.indeterminate = chosen > 0 && chosen < total;
    allBox.disabled = total === 0;
  }
  $("picker-selected").textContent = chosen + " of " + total + " selected";
  $("picker-estimate").textContent = "Estimated pages to save: " + chosen
    + " of " + total + ". Images and styles used by selected pages are included.";
  $("picker-start").disabled = chosen === 0;
  $("picker-start").textContent = chosen === 0 ? "Download selected pages"
    : chosen === 1 ? "Download 1 page" : "Download " + chosen + " pages";
  const none = $("picker-none");
  if (none) none.disabled = chosen === 0;
}

function setAllPages(checked) {
  pickerInputs().forEach((input) => { input.checked = checked; });
  updatePickerCount();
}

function filterPicker() {
  const input = $("picker-search");
  const query = input ? input.value.trim().toLowerCase() : "";
  document.querySelectorAll("#picker-groups .picker-group").forEach((group) => {
    let visible = 0;
    group.querySelectorAll(".picker-pages li").forEach((item) => {
      const match = !query || String(item.dataset.search || "").indexOf(query) !== -1;
      item.classList.toggle("hidden", !match);
      if (match) visible++;
    });
    group.classList.toggle("hidden", visible === 0);
    const details = group.querySelector("details");
    if (details) {
      if (query) details.open = true;
      else details.open = group.dataset.defaultOpen === "1";
    }
  });
}

function showPicker(data) {
  lastDiscovery = data;
  const pages = (data && data.pages) || [];
  if (!pages.length) {
    setPickerOpen(false);
    $("job").classList.remove("hidden");
    setState((data && data.stopped) ? "Stopped."
      : "No pages were found. Check the address and the log.");
    setStage("Finding pages");
    setActivity("No pages were found. Check the address and the log.");
    $("bar").className = "bar error";
    return;
  }
  const groups = new Map();
  pages.forEach((page) => {
    const section = page.section || "/";
    if (!groups.has(section)) groups.set(section, []);
    groups.get(section).push(page);
  });
  const sections = Array.from(groups.keys()).sort((a, b) =>
    a === "/" ? -1 : b === "/" ? 1 : a.localeCompare(b));
  const list = $("picker-groups");
  list.textContent = "";
  const openByDefault = pages.length <= 60;
  sections.forEach((section) => {
    const items = groups.get(section);
    const group = document.createElement("div");
    group.className = "picker-group";
    group.dataset.defaultOpen = openByDefault ? "1" : "0";
    const head = document.createElement("div");
    head.className = "picker-head";
    const sectionBox = document.createElement("input");
    sectionBox.type = "checkbox";
    sectionBox.className = "section-check";
    sectionBox.checked = true;
    sectionBox.dataset.section = section;
    sectionBox.title = "Select this section";
    sectionBox.setAttribute("aria-label",
      "Select section " + (section === "/" ? "top level" : section));
    sectionBox.addEventListener("change", () => {
      pickerInputs().forEach((input) => {
        if (input.dataset.section === section) input.checked = sectionBox.checked;
      });
      updatePickerCount();
    });
    const details = document.createElement("details");
    details.open = openByDefault;
    const summary = document.createElement("summary");
    const name = document.createElement("span");
    name.textContent = section === "/" ? "Top level" : section;
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = items.length === 1 ? "1 page" : items.length + " pages";
    summary.append(name, badge);
    details.appendChild(summary);
    const pageList = document.createElement("ul");
    pageList.className = "picker-pages";
    items.forEach((page) => {
      const li = document.createElement("li");
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.className = "page-check";
      input.checked = true;
      input.value = page.url;
      input.dataset.section = section;
      input.title = page.url;
      input.addEventListener("change", updatePickerCount);
      const text = document.createElement("span");
      text.textContent = page.path || page.url;
      label.append(input, text);
      li.dataset.search = ((page.path || "") + " " + page.url).toLowerCase();
      li.appendChild(label);
      pageList.appendChild(li);
    });
    details.appendChild(pageList);
    head.append(sectionBox, details);
    group.appendChild(head);
    list.appendChild(group);
  });
  const countText = pages.length === 1 ? "1 page" : pages.length + " pages";
  $("picker-count").textContent = countText;
  let note = "Found " + countText + " from links and sitemaps. Choose pages or whole sections to leave them out.";
  if (data.note) note += " " + data.note;
  $("picker-note").textContent = note;
  $("picker-search").value = "";
  $("picker-message").textContent = "";
  $("picker-message").style.color = "";
  filterPicker();
  updatePickerCount();
  setPickerOpen(true);
  setStage("Finding pages");
  setActivity("Found " + countText + ". Choose what to save.");
  $("bar").className = "bar done";
  setState((data.stopped ? "Stopped. Found " : "Found ") + countText
    + ". Pick pages below.");
  if ($("picker-search").focus) $("picker-search").focus();
}

async function downloadSelected() {
  if (running || !lastDiscovery) return;
  const chosen = pickerInputs().filter((input) => input.checked)
    .map((input) => input.value);
  const message = $("picker-message");
  if (!chosen.length) {
    message.textContent = "Pick at least one page.";
    message.style.color = "var(--err)";
    return;
  }
  const url = lastDiscovery.url || $("url").value.trim();
  message.textContent = "Starting download…";
  message.style.color = "";
  $("picker-start").disabled = true;
  $("picker-start").textContent = "Starting…";
  try {
    const payload = formPayload();
    payload.url = url;
    payload.pages = Math.max(Number($("pages").value || 500), chosen.length);
    payload.selected_pages = chosen;
    await api("/api/start", payload);
    lastDiscovery = null;
    setPickerOpen(false);
    resetJobView(url);
    setStage("Downloading");
    setActivity("Saving the selected pages and their files.");
    setBusy(true);
    startPolling();
  } catch (err) {
    setBusy(false);
    setState("Error: " + err.message);
    setStage("Finding pages");
    $("bar").className = "bar error";
    message.textContent = err.message;
    message.style.color = "var(--err)";
    updatePickerCount();
  }
}

async function addToQueue() {
  const url = $("url").value.trim();
  if (!url) { $("url").focus(); return; }
  const payload = formPayload();
  payload.url = url;
  try {
    const data = await api("/api/queue/add", payload);
    $("queue-message").textContent = data.started ? "" : "Added to queue: " + url;
    $("queue-message").style.color = "";
    if (data.started) {
      showView("home");
      lastDiscovery = null;
      setPickerOpen(false);
      resetJobView(url);
      setStage("Downloading");
      setActivity("Saving pages and files.");
      setBusy(true);
    }
    startPolling();
  } catch (err) {
    $("queue-message").textContent = err.message;
    $("queue-message").style.color = "var(--err)";
  }
}

$("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (running || paused) {
    await addToQueue();
    return;
  }
  const url = $("url").value.trim();
  if (!url) { $("url").focus(); return; }
  showView("home");
  lastDiscovery = null;
  setPickerOpen(false);
  resetJobView(url);
  setStage("Finding pages");
  setActivity("Finding pages to save. No files are saved yet.");
  setState("Finding pages…");
  setBusy(true);
  try {
    await api("/api/discover", formPayload());
    startPolling();
  } catch (err) {
    setBusy(false);
    setState("Error: " + err.message);
    setActivity("Could not start finding pages: " + err.message);
    $("bar").className = "bar error";
  }
});

$("picker-start").addEventListener("click", downloadSelected);
$("picker-all").addEventListener("change", () => setAllPages($("picker-all").checked));
$("picker-none").addEventListener("click", () => setAllPages(false));
$("picker-search").addEventListener("input", filterPicker);
$("picker-cancel").addEventListener("click", async () => {
  setPickerOpen(false);
  lastDiscovery = null;
  $("job").classList.add("hidden");
  setState("Ready.");
  setStage("Finding pages");
  setActivity("Ready. Enter a website address to find pages.");
  $("bar").className = "bar";
  try { await api("/api/discover/cancel", {}); } catch (err) { /* old list is hidden */ }
  startPolling();
  if ($("url").focus) $("url").focus();
});

$("queue-add").addEventListener("click", addToQueue);

$("queue-start").addEventListener("click", async () => {
  $("queue-start").disabled = true;
  $("queue-message").textContent = "";
  try {
    const data = await api("/api/queue/start", {});
    showView("home");
    lastDiscovery = null;
    setPickerOpen(false);
    if (data.url) resetJobView(data.url);
    setStage("Downloading");
    setState("Starting…");
    startPolling();
  } catch (err) {
    $("queue-message").textContent = err.message;
    $("queue-message").style.color = "var(--err)";
    $("queue-start").disabled = false;
  }
});

$("queue-clear").addEventListener("click", async () => {
  if (!confirm("Clear all waiting addresses from the queue?")) return;
  try {
    await api("/api/queue/clear", {});
    $("queue-message").textContent = "Queue cleared.";
    $("queue-message").style.color = "";
    startPolling();
  } catch (err) {
    $("queue-message").textContent = err.message;
    $("queue-message").style.color = "var(--err)";
  }
});

async function removeQueued(id) {
  try {
    await api("/api/queue/remove", {id});
    startPolling();
  } catch (err) {
    $("queue-message").textContent = err.message;
    $("queue-message").style.color = "var(--err)";
  }
}

$("pause").addEventListener("click", async () => {
  $("pause").disabled = true;
  $("queue-message").textContent = "";
  setState("Pausing…");
  setStage("Preparing the copy");
  setActivity("Pausing the download. Saved files stay in the folder.");
  try {
    await api("/api/pause", {});
    startPolling();
  } catch (err) {
    setState("Error: " + err.message);
    $("pause").disabled = false;
  }
});

$("resume").addEventListener("click", async () => {
  $("resume").disabled = true;
  $("queue-message").textContent = "";
  try {
    const data = await api("/api/resume", {});
    if (data.url) resetJobView(data.url);
    setStage("Preparing the copy");
    setState("Starting…");
    startPolling();
  } catch (err) {
    setState("Error: " + err.message);
    $("resume").disabled = false;
  }
});

$("stop").addEventListener("click", async () => {
  $("stop").disabled = true;
  $("queue-message").textContent = "";
  setState("Stopping…");
  setStage("Preparing the copy");
  setActivity("Stopping the download and keeping saved files.");
  try {
    await api("/api/stop", {});
    startPolling();
  } catch (err) {
    setState("Error: " + err.message);
  }
});

$("open-site").addEventListener("click", async () => {
  try { await api("/api/open", {target: "site"}); }
  catch (err) { alert(err.message); }
});

$("open-folder").addEventListener("click", async () => {
  try { await api("/api/open", {target: "folder"}); } catch (err) { alert(err.message); }
});

$("copy-path").addEventListener("click", async () => {
  if (!lastResult) return;
  try {
    await navigator.clipboard.writeText(lastResult.site_dir);
    $("copy-path").textContent = "Copied";
    setTimeout(() => { $("copy-path").textContent = "Copy folder path"; }, 1200);
  } catch (err) {
    alert(lastResult.site_dir);
  }
});

$("pick").addEventListener("click", async () => {
  $("pick").disabled = true;
  try {
    const data = await api("/api/folder", {});
    if (data.path) {
      $("out").textContent = data.path;
      if ($("settings-folder")) $("settings-folder").textContent = data.path;
    }
  } catch (err) {
    alert(err.message);
  }
  $("pick").disabled = false;
});

$("refresh").addEventListener("click", loadRecent);
$("recent-retry").addEventListener("click", () => {
  recentReturnFocus = true;
  loadRecent();
});
