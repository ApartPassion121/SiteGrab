let librarySearchActive = false;
let librarySearchQuery = "";
let librarySearchTimer = null;
let librarySearchRequest = 0;
let libraryRebuilding = false;
const LIBRARY_SEARCH_DELAY = 180;
const LIBRARY_SEARCH_MIN = 2;

function updateLibrarySearchNote() {
  const note = $("library-search-note");
  if (!note) return;
  const count = (librarySites || []).length;
  if (!count) {
    note.textContent = "Save a site to search its pages here.";
    return;
  }
  note.textContent = "Searches every saved page in " + count
    + (count === 1 ? " saved site." : " saved sites.")
    + " The index updates after each download.";
}

function updateLibrarySearchView() {
  const panel = $("library-search-panel");
  const grid = $("recent");
  const sort = $("library-sort");
  if (panel) panel.classList.toggle("hidden", !librarySearchActive);
  if (grid) grid.classList.toggle("hidden", librarySearchActive);
  if (sort) sort.disabled = librarySearchActive;
}

function setLibrarySearchQuery(value) {
  const query = String(value || "").trim();
  librarySearchQuery = query;
  if (librarySearchTimer) {
    clearTimeout(librarySearchTimer);
    librarySearchTimer = null;
  }
  librarySearchRequest += 1;
  const results = $("library-results");
  const errorBox = $("library-search-error");
  const status = $("library-search-status");
  if (errorBox) errorBox.classList.add("hidden");
  if (results) results.textContent = "";
  if (!query) {
    librarySearchActive = false;
    updateLibrarySearchView();
    if (status) status.textContent = "";
    return;
  }
  librarySearchActive = true;
  updateLibrarySearchView();
  if (query.length < LIBRARY_SEARCH_MIN) {
    if (status) status.textContent = "Type at least " + LIBRARY_SEARCH_MIN
      + " letters to search saved pages.";
    return;
  }
  if (status) status.textContent = "Searching saved pages…";
  librarySearchTimer = setTimeout(() => {
    librarySearchTimer = null;
    runLibrarySearch();
  }, LIBRARY_SEARCH_DELAY);
}

async function runLibrarySearch() {
  const query = librarySearchQuery;
  if (!librarySearchActive || query.length < LIBRARY_SEARCH_MIN) return;
  const request = ++librarySearchRequest;
  const errorBox = $("library-search-error");
  const results = $("library-results");
  const status = $("library-search-status");
  if (errorBox) errorBox.classList.add("hidden");
  if (results) results.textContent = "";
  if (status) status.textContent = "Searching saved pages…";
  try {
    const data = await api("/api/recent/search", {query});
    if (request !== librarySearchRequest || !librarySearchActive
        || query !== librarySearchQuery) return;
    renderLibrarySearchResults(data, query);
  } catch (err) {
    if (request !== librarySearchRequest || !librarySearchActive
        || query !== librarySearchQuery) return;
    if (status) status.textContent = "";
    if (errorBox) {
      errorBox.classList.remove("hidden");
      $("library-search-error-text").textContent = "Search could not finish: "
        + (err && err.message ? err.message : "unknown error");
    }
  }
}

function refreshLibrarySearch() {
  if (!librarySearchActive) return;
  if (librarySearchTimer) {
    clearTimeout(librarySearchTimer);
    librarySearchTimer = null;
  }
  if (librarySearchQuery.length < LIBRARY_SEARCH_MIN) return;
  runLibrarySearch();
}

function appendMarkedParts(parent, parts, fallback) {
  parent.textContent = "";
  if (!Array.isArray(parts) || !parts.length) {
    parent.textContent = String(fallback || "");
    return;
  }
  let added = false;
  parts.forEach((part) => {
    if (!part || typeof part.text !== "string" || !part.text) return;
    added = true;
    if (part.mark) {
      const mark = document.createElement("mark");
      mark.textContent = part.text;
      parent.appendChild(mark);
    } else {
      parent.appendChild(document.createTextNode(part.text));
    }
  });
  if (!added) parent.textContent = String(fallback || "");
}

function renderLibrarySearchResults(data, query) {
  const results = Array.isArray(data.results) ? data.results : [];
  const list = $("library-results");
  const status = $("library-search-status");
  const errorBox = $("library-search-error");
  if (errorBox) errorBox.classList.add("hidden");
  if (!list) return;
  list.textContent = "";
  const total = Number(data.total) || results.length;
  const sites = Number(data.sites) || 0;
  const matchedSites = Number(data.matched_sites) || 0;
  let text = "";
  if (!total) {
    text = "No saved page matches \"" + query + "\".";
  } else if (data.truncated) {
    text = "Showing the first " + results.length + " of " + total
      + " matching pages in " + matchedSites + " of " + sites
      + (sites === 1 ? " saved site." : " saved sites.");
  } else {
    text = total + (total === 1 ? " matching page" : " matching pages")
      + " in " + matchedSites + " of " + sites
      + (sites === 1 ? " saved site." : " saved sites.");
  }
  const unindexed = Array.isArray(data.unindexed) ? data.unindexed : [];
  if (unindexed.length) {
    text += " Could not read the index for " + unindexed.join(", ")
      + ". Press Rebuild index.";
  }
  if (status) status.textContent = text;
  results.forEach((result) => {
    const item = document.createElement("li");
    item.className = "search-result";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "search-result-button";
    const site = document.createElement("span");
    site.className = "search-result-site";
    site.textContent = String(result.site || "");
    button.appendChild(site);
    const title = document.createElement("span");
    title.className = "search-result-title";
    appendMarkedParts(title, result.title_parts, result.title || result.page || "");
    button.appendChild(title);
    const excerpt = document.createElement("span");
    excerpt.className = "search-result-excerpt";
    if (result.excerpt) {
      appendMarkedParts(excerpt, result.excerpt_parts, result.excerpt);
    } else {
      excerpt.classList.add("muted");
      excerpt.textContent = "No page text is available for this page.";
    }
    button.appendChild(excerpt);
    button.addEventListener("click", () => openLibraryResult(result));
    item.appendChild(button);
    list.appendChild(item);
  });
}

async function openLibraryResult(result) {
  try {
    await api("/api/recent/open", {site: result.site, page: result.page});
  } catch (err) {
    const status = $("library-search-status");
    if (status) status.textContent = "Could not open that page: "
      + (err && err.message ? err.message : "unknown error");
  }
}

async function rebuildLibraryIndex() {
  if (libraryRebuilding) return;
  libraryRebuilding = true;
  const button = $("library-rebuild-index");
  const message = $("library-index-message");
  if (button) {
    button.disabled = true;
    button.textContent = "Rebuilding…";
  }
  if (message) message.textContent = "Rebuilding the search index for every saved site…";
  try {
    const data = await api("/api/recent/rebuild-index", {});
    const sites = Number(data.sites) || 0;
    const pages = Number(data.pages) || 0;
    const failed = Array.isArray(data.failed) ? data.failed : [];
    let text = "Index rebuilt for " + sites
      + (sites === 1 ? " saved site" : " saved sites")
      + " (" + pages + (pages === 1 ? " saved page)." : " saved pages).");
    if (failed.length) text += " Could not rebuild: " + failed.join(", ") + ".";
    if (message) message.textContent = text;
    refreshLibrarySearch();
  } catch (err) {
    if (message) message.textContent = "Index could not be rebuilt: "
      + (err && err.message ? err.message : "unknown error");
  } finally {
    libraryRebuilding = false;
    if (button) {
      button.disabled = false;
      button.textContent = "Rebuild index";
    }
  }
}
