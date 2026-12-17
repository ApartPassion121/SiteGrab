"""Build and serve a small word list for a saved site.

While a crawl saves HTML pages, it keeps the title and the different visible
words of each page in ``.sitegrab-search.json``. The local viewer adds a
small search box to each served page. Search runs in the browser against
this local list, so it needs no internet connection and no other server.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from html.parser import HTMLParser

INDEX_NAME = ".sitegrab-search.json"
INDEX_VERSION = 1
WRITE_SECONDS = 2.0
MAX_WORDS_PER_PAGE = 1000
MAX_WORD_LENGTH = 48
MIN_WORD_LENGTH = 2
MAX_TITLE_LENGTH = 240
# Scripts that do not put spaces between words: keep pairs of characters.
CJK_RANGES = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af"

VIEWER_SCRIPT_PATH = "/_sitegrab/search.js"
VIEWER_INDEX_PATH = "/_sitegrab/search.json"
VIEWER_SNIPPET = b'<script src="/_sitegrab/search.js" defer></script>'

# Common English words add little to search results. Other languages keep
# all of their words, because this small list is for English text.
STOP_WORDS = frozenset("""
a about above after again against all also am an and any are as at be because
been before being below between both but by can could did do does doing down
during each few for from further had has have having he her here hers herself
him himself his how i if in into is it its itself just me more most my myself
no nor not now of off on once only or other our ours ourselves out over own
same she should so some such than that the their theirs them themselves then
there these they this those through to too under until up very was we were
what when where which while who whom why will with would you your yours
yourself yourselves
""".split())

_TOKEN_RE = re.compile(r"[%s]+|[^\W_]+" % CJK_RANGES, re.UNICODE)
_CJK_RUN_RE = re.compile(r"^[%s]+$" % CJK_RANGES)


class _TextExtractor(HTMLParser):
    """Collect the title and visible text of a saved HTML page."""

    SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts = []
        self.text_parts = []
        self._skip = 0
        self._in_title = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "title":
            if not self._skip:
                self._in_title += 1
        elif tag in self.SKIP_TAGS:
            self._skip += 1

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            if self._in_title:
                self._in_title -= 1
        elif tag in self.SKIP_TAGS:
            if self._skip:
                self._skip -= 1

    def handle_data(self, data):
        if self._skip:
            return
        if self._in_title:
            self.title_parts.append(data)
        else:
            self.text_parts.append(data)


def _normalize_title(parts):
    return " ".join("".join(parts).split())[:MAX_TITLE_LENGTH]


def _word_list(text):
    words = []
    seen = set()
    for match in _TOKEN_RE.finditer(text.lower()):
        raw = match.group(0)
        if _CJK_RUN_RE.match(raw) and len(raw) > 1:
            pieces = [raw[index:index + 2] for index in range(len(raw) - 1)]
        else:
            pieces = [raw]
        for word in pieces:
            if len(word) < MIN_WORD_LENGTH or len(word) > MAX_WORD_LENGTH:
                continue
            if word in STOP_WORDS or word in seen:
                continue
            seen.add(word)
            words.append(word)
            if len(words) >= MAX_WORDS_PER_PAGE:
                return words
    return words


def extract_page(html_text):
    """Return (title, words) for one saved HTML page."""
    parser = _TextExtractor()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        pass
    title = _normalize_title(parser.title_parts)
    body = " ".join(parser.text_parts)
    return title, _word_list(title + " " + body)


def _safe_rel(rel):
    if not isinstance(rel, str) or not rel:
        return False
    if rel.startswith("/") or "\\" in rel or "\x00" in rel:
        return False
    return all(part not in ("", ".", "..") for part in rel.split("/"))


def _decode_html(data):
    for encoding in ("utf-8", "windows-1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _build_index(pages):
    rels = sorted(rel for rel in pages if _safe_rel(rel))
    page_list = []
    word_map = {}
    for position, rel in enumerate(rels):
        item = pages[rel]
        page_list.append({
            "path": rel,
            "title": item.get("title") or "",
            "url": item.get("url") or "",
        })
        for word in item.get("words") or ():
            word_map.setdefault(word, []).append(position)
    return {
        "version": INDEX_VERSION,
        "updated": time.strftime("%Y-%m-%d %H:%M"),
        "pages": page_list,
        "words": {word: word_map[word] for word in sorted(word_map)},
    }


class SearchIndex:
    """Keep one site's word list in memory and write it while saving."""

    def __init__(self, site_dir):
        self.site_dir = os.path.abspath(site_dir)
        self.index_path = os.path.join(self.site_dir, INDEX_NAME)
        self._pages = {}
        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._last_write = 0.0
        self._dirty = False

    def page_count(self):
        with self._lock:
            return len(self._pages)

    def load(self):
        """Read a word list from an earlier run. True when one was found."""
        try:
            with open(self.index_path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        page_list = data.get("pages")
        word_map = data.get("words")
        if not isinstance(page_list, list) or not isinstance(word_map, dict):
            return False
        pages = {}
        positions = {}
        for position, item in enumerate(page_list):
            if not isinstance(item, dict):
                continue
            rel = item.get("path")
            if not _safe_rel(rel):
                continue
            if rel not in pages:
                title = item.get("title")
                url = item.get("url")
                pages[rel] = {
                    "title": (title if isinstance(title, str) else "")[:MAX_TITLE_LENGTH],
                    "url": url if isinstance(url, str) else "",
                    "words": set(),
                }
            positions[position] = rel
        for word, ids in word_map.items():
            if not isinstance(word, str) or not word or not isinstance(ids, list):
                continue
            for position in ids:
                if (isinstance(position, int) and not isinstance(position, bool)
                        and position in positions):
                    pages[positions[position]]["words"].add(word)
        with self._lock:
            self._pages = pages
            self._dirty = False
        return True

    def update(self, rel, url, html_text, write_now=False):
        """Add or replace one saved page in the word list."""
        if not _safe_rel(rel):
            return
        title, words = extract_page(html_text)
        with self._lock:
            self._pages[rel] = {
                "title": title,
                "url": str(url or ""),
                "words": set(words),
            }
            self._dirty = True
        self.write(force=write_now)

    def add_missing(self):
        """Add saved HTML pages that are not in the word list yet.

        A site saved by an older version, or one that was stopped before
        all pages were saved, still gets a word list on the next save.
        """
        added = 0
        for folder, dirs, names in os.walk(self.site_dir):
            dirs[:] = [name for name in dirs
                       if not name.startswith(".") and name != "__MACOSX"]
            for name in names:
                if name.startswith("."):
                    continue
                if os.path.splitext(name)[1].lower() not in (".html", ".htm", ".xhtml"):
                    continue
                full = os.path.join(folder, name)
                rel = os.path.relpath(full, self.site_dir).replace(os.sep, "/")
                if not _safe_rel(rel):
                    continue
                with self._lock:
                    if rel in self._pages:
                        continue
                try:
                    with open(full, "rb") as handle:
                        data = handle.read()
                except OSError:
                    continue
                title, words = extract_page(_decode_html(data))
                with self._lock:
                    if rel in self._pages:
                        continue
                    self._pages[rel] = {
                        "title": title,
                        "url": "",
                        "words": set(words),
                    }
                    self._dirty = True
                added += 1
        self.write()
        return added

    def write(self, force=False):
        """Write the word list. Normal writes are limited to one per 2s.

        ``force`` skips the wait, but never rewrites a clean list.
        """
        with self._io_lock:
            now = time.monotonic()
            with self._lock:
                if not self._dirty:
                    return False
                if not force and now - self._last_write < WRITE_SECONDS:
                    return False
                snapshot = {}
                for rel, item in self._pages.items():
                    if not _safe_rel(rel):
                        continue
                    full = os.path.join(self.site_dir, *rel.split("/"))
                    if os.path.isfile(full):
                        snapshot[rel] = item
                self._last_write = now
            data = _build_index(snapshot)
            temporary = "%s.%s.part" % (self.index_path, uuid.uuid4().hex)
            try:
                with open(temporary, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=False,
                              separators=(",", ":"))
                os.replace(temporary, self.index_path)
            except OSError:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            with self._lock:
                self._dirty = False
                for rel in list(self._pages):
                    if rel not in snapshot:
                        self._pages.pop(rel, None)
            return True


def index_response(root):
    """The word list JSON for the viewer, or a clear 'missing' reply."""
    path = os.path.join(os.path.abspath(root), INDEX_NAME)
    data = None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = None
    if (isinstance(data, dict) and isinstance(data.get("pages"), list)
            and isinstance(data.get("words"), dict)):
        payload = dict(data)
        payload.setdefault("version", INDEX_VERSION)
        return json.dumps(payload, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
    missing = {"version": INDEX_VERSION, "missing": True, "pages": [], "words": {}}
    return json.dumps(missing, separators=(",", ":")).encode("utf-8")


VIEWER_JS = r"""
(function () {
  if (window.top !== window.self) { return; }
  if (document.getElementById("sitegrab-search-host")) { return; }
  var INDEX_URL = "__INDEX_PATH__";
  var host = document.createElement("div");
  host.id = "sitegrab-search-host";
  host.style.cssText = "position:fixed!important;right:16px!important;bottom:16px!important;z-index:2147483647!important;display:block!important;margin:0!important;padding:0!important;border:0!important;background:none!important;";
  var shadow = host.attachShadow ? host.attachShadow({ mode: "open" }) : host;
  shadow.innerHTML = '<style>' +
    ':host{all:initial}' +
    '[hidden]{display:none!important}' +
    '*{box-sizing:border-box}' +
    '.panel{width:360px;max-width:calc(100vw - 32px);background:#fff;color:#1d1d1f;border:1px solid rgba(0,0,0,.18);border-radius:14px;box-shadow:0 8px 28px rgba(0,0,0,.22);overflow:hidden;font:14px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;text-align:left;}' +
    '.bar{display:flex;align-items:center;gap:6px;padding:8px;}' +
    '.bar input{flex:1;min-width:0;width:auto;margin:0;font:inherit;padding:8px 10px;border:1px solid #c7c7cc;border-radius:9px;background:#fff;color:#1d1d1f;outline:none;box-shadow:none;}' +
    '.bar input:focus{border-color:#0066cc;box-shadow:0 0 0 3px rgba(0,102,204,.18);}' +
    '.bar button{font:inherit;border:0;background:transparent;color:#555;cursor:pointer;border-radius:8px;padding:6px 9px;line-height:1;}' +
    '.bar button:hover{background:#f0f0f2;color:#111;}' +
    '.status{display:none;padding:0 12px 8px;color:#555;font-size:12.5px;}' +
    '.status.show{display:block;}' +
    '.results{display:none;list-style:none;margin:0;padding:0;max-height:min(50vh,420px);overflow:auto;border-top:1px solid #e5e5ea;}' +
    '.results.show{display:block;}' +
    '.results li{border-bottom:1px solid #f0f0f2;}' +
    '.results li:last-child{border-bottom:0;}' +
    '.results a{display:block;padding:9px 12px;text-decoration:none;color:#1d1d1f;}' +
    '.results a:hover,.results a:focus{background:#f2f7ff;outline:none;}' +
    '.title{display:block;font-weight:600;font-size:13.5px;overflow-wrap:anywhere;}' +
    '.path{display:block;color:#6e6e73;font-size:11.5px;margin-top:2px;overflow-wrap:anywhere;}' +
    '.open{background:#fff;border:1px solid rgba(0,0,0,.2);box-shadow:0 4px 14px rgba(0,0,0,.18);padding:8px 14px;font:600 13.5px/1.2 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;color:#1d1d1f;cursor:pointer;border-radius:10px;}' +
    '.open:hover{background:#f5f5f7;}' +
    '</style>' +
    '<div class="panel" id="panel">' +
      '<div class="bar">' +
        '<input id="q" type="search" autocomplete="off" spellcheck="false" placeholder="Search this saved site" aria-label="Search this saved site">' +
        '<button id="close" type="button" title="Close search" aria-label="Close search">x</button>' +
      '</div>' +
      '<div id="status" class="status" role="status" aria-live="polite"></div>' +
      '<ol id="results" class="results" aria-label="Search results"></ol>' +
    '</div>' +
    '<button id="open" class="open" type="button" hidden>Search</button>';
  var panel = shadow.getElementById("panel");
  var openBtn = shadow.getElementById("open");
  var input = shadow.getElementById("q");
  var closeBtn = shadow.getElementById("close");
  var status = shadow.getElementById("status");
  var results = shadow.getElementById("results");
  var indexPromise = null;
  var timer = 0;

  function loadIndex() {
    if (!indexPromise) {
      indexPromise = fetch(INDEX_URL, { cache: "no-store" }).then(function (reply) {
        if (!reply.ok) { throw new Error("HTTP " + reply.status); }
        return reply.json();
      }).catch(function () {
        return { missing: true, pages: [], words: {} };
      });
    }
    return indexPromise;
  }

  function tokenize(text) {
    var pattern = /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]+|[\p{L}\p{N}]+/gu;
    var cjk = /^[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]+$/;
    var found = String(text || "").toLowerCase().match(pattern) || [];
    var out = [];
    for (var i = 0; i < found.length; i++) {
      var part = found[i];
      if (cjk.test(part)) {
        for (var j = 0; j + 1 < part.length; j++) { out.push(part.slice(j, j + 2)); }
      } else if (part.length >= 2) {
        out.push(part);
      }
    }
    return out;
  }

  function pageHref(path) {
    return "/" + String(path || "").split("/").filter(Boolean).map(encodeURIComponent).join("/");
  }

  function findPages(index, tokens) {
    var words = index.words || {};
    var matched = null;
    for (var t = 0; t < tokens.length; t++) {
      var token = tokens[t];
      var hit = new Set();
      for (var word in words) {
        if (Object.prototype.hasOwnProperty.call(words, word) &&
            (word === token || word.indexOf(token) === 0)) {
          var ids = words[word] || [];
          for (var j = 0; j < ids.length; j++) { hit.add(ids[j]); }
        }
      }
      if (matched === null) {
        matched = hit;
      } else {
        var next = new Set();
        matched.forEach(function (id) { if (hit.has(id)) { next.add(id); } });
        matched = next;
      }
      if (!matched.size) { break; }
    }
    var out = [];
    if (!matched) { return out; }
    matched.forEach(function (id) {
      var page = (index.pages || [])[id];
      if (page && page.path) { out.push({ page: page, id: id }); }
    });
    out.sort(function (a, b) {
      var at = String(a.page.title || "").toLowerCase();
      var bt = String(b.page.title || "").toLowerCase();
      var ah = 0;
      var bh = 0;
      for (var i = 0; i < tokens.length; i++) {
        if (at.indexOf(tokens[i]) >= 0) { ah += 1; }
        if (bt.indexOf(tokens[i]) >= 0) { bh += 1; }
      }
      if (ah !== bh) { return bh - ah; }
      return a.id - b.id;
    });
    return out.map(function (item) { return item.page; });
  }

  function showResults(found, query) {
    results.textContent = "";
    if (!found.length) {
      results.classList.remove("show");
      status.textContent = 'No pages match "' + query + '".';
      status.classList.add("show");
      return;
    }
    var limit = Math.min(found.length, 40);
    for (var i = 0; i < limit; i++) {
      var page = found[i];
      var item = document.createElement("li");
      var link = document.createElement("a");
      link.href = pageHref(page.path);
      var title = document.createElement("span");
      title.className = "title";
      title.textContent = page.title || page.path || "Untitled page";
      var path = document.createElement("span");
      path.className = "path";
      path.textContent = page.path || "";
      link.appendChild(title);
      link.appendChild(path);
      item.appendChild(link);
      results.appendChild(item);
    }
    results.classList.add("show");
    var label = found.length === 1 ? "1 page found" : found.length + " pages found";
    if (found.length > limit) { label += " (first " + limit + " shown)"; }
    status.textContent = label;
    status.classList.add("show");
  }

  function runSearch() {
    var query = input.value.trim();
    if (!query) {
      results.textContent = "";
      results.classList.remove("show");
      status.textContent = "";
      status.classList.remove("show");
      return;
    }
    var tokens = tokenize(query);
    if (!tokens.length) {
      results.textContent = "";
      results.classList.remove("show");
      status.textContent = "Type at least 2 letters for each word.";
      status.classList.add("show");
      return;
    }
    status.textContent = "Searching...";
    status.classList.add("show");
    results.classList.remove("show");
    loadIndex().then(function (index) {
      if (input.value.trim() !== query) { return; }
      if (index.missing || !index.pages || !index.pages.length) {
        results.textContent = "";
        results.classList.remove("show");
        status.textContent = "No search word list for this saved site yet. Save the site again to add it.";
        status.classList.add("show");
        return;
      }
      showResults(findPages(index, tokens), query);
    });
  }

  input.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(runSearch, 80);
  });
  input.addEventListener("focus", function () { loadIndex(); });
  input.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      if (input.value) {
        input.value = "";
        runSearch();
      } else {
        input.blur();
      }
    }
  });
  closeBtn.addEventListener("click", function () {
    panel.hidden = true;
    openBtn.hidden = false;
    openBtn.focus();
  });
  openBtn.addEventListener("click", function () {
    panel.hidden = false;
    openBtn.hidden = true;
    input.focus();
  });
  (document.body || document.documentElement).appendChild(host);
})();
""".replace("__INDEX_PATH__", VIEWER_INDEX_PATH)
