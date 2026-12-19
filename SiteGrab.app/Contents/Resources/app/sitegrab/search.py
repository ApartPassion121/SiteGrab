"""Search indexes and library-wide search for saved sites.

While a crawl saves HTML pages, it keeps the title, a short text copy and
the different words of each page in ``.sitegrab-search.json``. The local
viewer uses the word list for its own search box. Saved sites uses the
same per-site index for one search across every saved site, with a short
excerpt around the matched words.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import threading
import time
import uuid
from collections import OrderedDict

from . import changes, site_profiles

INDEX_NAME = ".sitegrab-search.json"
INDEX_VERSION = 2
WRITE_SECONDS = 2.0
MAX_WORDS_PER_PAGE = 1000
MAX_WORD_LENGTH = 48
MIN_WORD_LENGTH = 2
MAX_TITLE_LENGTH = 240
MAX_TEXT_PER_PAGE = 12000
MAX_TEXT_CHARS_PER_SITE = 1500000
MAX_HTML_BYTES = 4 * 1024 * 1024
MAX_INDEX_BYTES = 32 * 1024 * 1024
EXCERPT_CHARS = 220
EXCERPT_BEFORE = 70
MAX_LIBRARY_RESULTS = 50
MAX_QUERY_CHARS = 300
MAX_QUERY_TOKENS = 12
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


def _normalize_title(value):
    if isinstance(value, (list, tuple)):
        value = "".join(str(part) for part in value)
    return " ".join(str(value or "").split())[:MAX_TITLE_LENGTH]


def _word_list_info(text):
    words = []
    seen = set()
    complete = True
    for match in _TOKEN_RE.finditer(str(text or "").lower()):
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
            if len(words) >= MAX_WORDS_PER_PAGE:
                complete = False
                return words, complete
            seen.add(word)
            words.append(word)
    return words, complete


def extract_document(html_text):
    """Return the title, text, words and limits for one saved HTML page."""
    title, body = changes.extract_text(html_text or "")
    title = _normalize_title(title)
    flat = " ".join(str(body or "").split())
    if len(title) >= 8 and flat.lower().startswith(title.lower()):
        rest = flat[len(title):]
        if rest and not rest[0].isalnum():
            stripped = rest.lstrip(" -–—:|·.,;")
            if stripped:
                flat = stripped
    text = flat
    truncated = False
    if len(text) > MAX_TEXT_PER_PAGE:
        text = text[:MAX_TEXT_PER_PAGE]
        truncated = True
    words, words_complete = _word_list_info(title + " " + flat)
    return {
        "title": title,
        "text": text,
        "words": words,
        "truncated": truncated,
        "words_complete": words_complete,
    }


def extract_page(html_text):
    """Return (title, words) for one saved HTML page."""
    document = extract_document(html_text)
    return document["title"], document["words"]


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


def _read_page_document(site_dir, rel):
    full = os.path.join(site_dir, *rel.split("/"))
    try:
        with open(full, "rb") as handle:
            data = handle.read(MAX_HTML_BYTES + 1)
    except OSError:
        return None
    clipped = len(data) > MAX_HTML_BYTES
    if clipped:
        data = data[:MAX_HTML_BYTES]
    document = extract_document(_decode_html(data))
    if clipped:
        document["truncated"] = True
    return document


def _page_entry(document, url):
    return {
        "title": document["title"],
        "url": str(url or ""),
        "words": set(document["words"]),
        "text": document["text"],
        "truncated": document["truncated"],
        "words_complete": document["words_complete"],
    }


def _clip_text(text, limit):
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > 0:
        cut = cut[:space]
    return cut.rstrip()


def _encode_index(data):
    return json.dumps(data, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _fit_index_data(data):
    """Keep an index within MAX_INDEX_BYTES before it is written.

    Stored page text goes first, then pages from the end of the sorted
    list. The word map stays correct for every page that remains.
    """
    if len(_encode_index(data)) <= MAX_INDEX_BYTES:
        return data
    data = dict(data)
    raw_texts = data.get("texts")
    texts = raw_texts if isinstance(raw_texts, dict) else {}
    data["texts"] = {}
    if texts and len(_encode_index(data)) <= MAX_INDEX_BYTES:
        ordered = [page.get("path") for page in data.get("pages") or []
                   if isinstance(page, dict) and page.get("path") in texts]
        low, high = 0, len(ordered)
        best = {}
        while low <= high:
            middle = (low + high) // 2
            candidate = {rel: texts[rel] for rel in ordered[:middle]}
            data["texts"] = candidate
            if len(_encode_index(data)) <= MAX_INDEX_BYTES:
                best = candidate
                low = middle + 1
            else:
                high = middle - 1
        data["texts"] = best
        if len(_encode_index(data)) <= MAX_INDEX_BYTES:
            return data
    pages = list(data.get("pages") or [])
    word_map = data.get("words") if isinstance(data.get("words"), dict) else {}

    def with_pages(keep):
        subset_pages = [dict(page) for page in pages[:keep]
                        if isinstance(page, dict)]
        subset_words = {}
        for word, ids in word_map.items():
            if not isinstance(word, str) or not isinstance(ids, list):
                continue
            kept = [position for position in ids
                    if isinstance(position, int)
                    and not isinstance(position, bool)
                    and 0 <= position < keep]
            if kept:
                subset_words[word] = kept
        result = dict(data)
        result["pages"] = subset_pages
        result["words"] = subset_words
        result["texts"] = {}
        return result

    low, high = 0, len(pages)
    best = with_pages(0)
    while low <= high:
        middle = (low + high) // 2
        candidate = with_pages(middle)
        if len(_encode_index(candidate)) <= MAX_INDEX_BYTES:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    return best


def _write_index_file(path, data):
    data = _fit_index_data(data)
    raw = _encode_index(data)
    temporary = "%s.%s.part" % (path, uuid.uuid4().hex)
    try:
        with open(temporary, "wb") as handle:
            handle.write(raw)
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _build_index(pages):
    rels = sorted(rel for rel in pages if _safe_rel(rel))
    page_list = []
    word_map = {}
    texts = {}
    remaining = MAX_TEXT_CHARS_PER_SITE
    for position, rel in enumerate(rels):
        item = pages[rel]
        raw_text = item.get("text")
        raw_text = raw_text if isinstance(raw_text, str) else ""
        text = _clip_text(raw_text, remaining)
        truncated = bool(item.get("truncated")) or len(text) < len(raw_text)
        remaining = max(0, remaining - len(text))
        if text:
            texts[rel] = text
        page = {
            "path": rel,
            "title": item.get("title") or "",
            "url": item.get("url") or "",
        }
        if truncated:
            page["truncated"] = True
        if item.get("words_complete") is False:
            page["words_complete"] = False
        page_list.append(page)
        for word in item.get("words") or ():
            word_map.setdefault(word, []).append(position)
    data = {
        "version": INDEX_VERSION,
        "updated": time.strftime("%Y-%m-%d %H:%M"),
        "pages": page_list,
        "words": {word: word_map[word] for word in sorted(word_map)},
        "texts": texts,
    }
    return _fit_index_data(data)


def _read_index_file(path):
    """Read and check one index file. None means it must be rebuilt."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_INDEX_BYTES + 1)
        if len(data) > MAX_INDEX_BYTES:
            return None
        raw = json.loads(data.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return _parse_index(raw)


def _parse_index(data):
    """Check an index object and make its search data easy to use."""
    if not isinstance(data, dict):
        return None
    try:
        version = int(data.get("version") or 0)
    except (TypeError, ValueError):
        return None
    if version != INDEX_VERSION:
        return None
    page_list = data.get("pages")
    word_map = data.get("words")
    raw_texts = data.get("texts")
    if (not isinstance(page_list, list) or not isinstance(word_map, dict)
            or not isinstance(raw_texts, dict)):
        return None
    pages = []
    seen = set()
    for item in page_list:
        if not isinstance(item, dict):
            return None
        rel = item.get("path")
        if not _safe_rel(rel) or rel in seen:
            return None
        seen.add(rel)
        title = item.get("title")
        url = item.get("url")
        pages.append({
            "path": rel,
            "title": (title if isinstance(title, str) else "")[:MAX_TITLE_LENGTH],
            "url": url if isinstance(url, str) else "",
            "truncated": item.get("truncated") is True,
            "words_complete": item.get("words_complete") is not False,
        })
    count = len(pages)
    words = {}
    for word, ids in word_map.items():
        if not isinstance(word, str) or not word or not isinstance(ids, list):
            continue
        clean = []
        seen_positions = set()
        for position in ids:
            if (isinstance(position, int) and not isinstance(position, bool)
                    and 0 <= position < count
                    and position not in seen_positions):
                seen_positions.add(position)
                clean.append(position)
        if clean:
            words[word] = clean
    texts = {}
    for page in pages:
        text = raw_texts.get(page["path"], "")
        if isinstance(text, str) and text:
            texts[page["path"]] = text
    return {
        "version": INDEX_VERSION,
        "pages": pages,
        "texts": texts,
        "words": words,
        "sorted_words": sorted(words),
    }


class SearchIndex:
    """Keep one site's word list in memory and write it while saving."""

    def __init__(self, site_dir):
        self.site_dir = os.path.abspath(site_dir)
        self.index_path = os.path.join(self.site_dir, INDEX_NAME)
        self._pages = {}
        self._lock = threading.RLock()
        self._io_lock = threading.Lock()
        self._site_lock = _site_lock(self.site_dir)
        self._last_write = 0.0
        self._dirty = False
        self._revision = 0

    def page_count(self):
        with self._lock:
            return len(self._pages)

    def load(self):
        """Read an index from an earlier run. True when it is current."""
        with self._site_lock:
            parsed = _read_index_file(self.index_path)
        if parsed is None:
            return False
        pages = {}
        for item in parsed["pages"]:
            rel = item["path"]
            pages[rel] = {
                "title": item["title"],
                "url": item["url"],
                "words": set(),
                "text": parsed["texts"].get(rel, ""),
                "truncated": item["truncated"],
                "words_complete": item["words_complete"],
            }
        for word, ids in parsed["words"].items():
            for position in ids:
                rel = parsed["pages"][position]["path"]
                pages[rel]["words"].add(word)
        visible = {rel for rel, _url in changes._saved_pages(self.site_dir)}
        pruned = False
        for rel in list(pages):
            if rel not in visible:
                pages.pop(rel, None)
                pruned = True
        with self._lock:
            self._pages = pages
            self._dirty = pruned
            self._revision += 1
        return True

    def update(self, rel, url, html_text, write_now=False):
        """Add or replace one saved page in the site index."""
        if not _safe_rel(rel):
            return
        document = extract_document(html_text)
        with self._lock:
            self._pages[rel] = _page_entry(document, url)
            self._dirty = True
            self._revision += 1
        self.write(force=write_now)

    def add_missing(self):
        """Add saved pages that are not in the site index yet.

        A site saved by an older version, or one that was stopped before
        all pages were saved, still gets an index on the next save.
        """
        added = 0
        for rel, url in changes._saved_pages(self.site_dir):
            with self._lock:
                if rel in self._pages:
                    continue
            document = _read_page_document(self.site_dir, rel)
            if document is None:
                continue
            with self._lock:
                if rel in self._pages:
                    continue
                self._pages[rel] = _page_entry(document, url)
                self._dirty = True
                self._revision += 1
            added += 1
        self.write()
        return added

    def write(self, force=False):
        """Write the index. Normal writes are limited to one per 2s.

        ``force`` skips the wait, but never rewrites a clean index.
        """
        with self._io_lock:
            now = time.monotonic()
            with self._lock:
                if not self._dirty:
                    return False
                if not force and now - self._last_write < WRITE_SECONDS:
                    return False
            with self._site_lock:
                visible = {rel for rel, _url in changes._saved_pages(self.site_dir)}
                snapshot = {}
                with self._lock:
                    for rel, item in self._pages.items():
                        if rel in visible and _safe_rel(rel):
                            snapshot[rel] = item
                    revision = self._revision
                self._last_write = now
                _write_index_file(self.index_path, _build_index(snapshot))
                with self._lock:
                    if self._revision == revision:
                        self._dirty = False
                        for rel in list(self._pages):
                            if rel not in snapshot:
                                self._pages.pop(rel, None)
                    else:
                        self._dirty = True
            return True


def build_site_index(site_dir):
    """Read every saved page in one site and return a new index object."""
    site_dir = os.path.abspath(site_dir)
    pages = {}
    for rel, url in changes._saved_pages(site_dir):
        document = _read_page_document(site_dir, rel)
        if document is None:
            continue
        pages[rel] = _page_entry(document, url)
    return _build_index(pages)


_INDEX_CACHE = OrderedDict()
_INDEX_CACHE_LOCK = threading.Lock()
MAX_INDEX_CACHE = 24
_SITE_LOCKS = {}
_SITE_LOCKS_LOCK = threading.Lock()


def _site_lock(site_dir):
    """One lock for each saved site's index file."""
    key = os.path.realpath(os.fspath(site_dir))
    with _SITE_LOCKS_LOCK:
        lock = _SITE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SITE_LOCKS[key] = lock
        return lock


def _file_stamp(path):
    try:
        stat = os.stat(path)
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return None


def _cache_get(index_path, stamp):
    key = os.path.realpath(index_path)
    with _INDEX_CACHE_LOCK:
        entry = _INDEX_CACHE.get(key)
        if entry is None:
            return None
        if stamp is not None and entry[0] == stamp:
            _INDEX_CACHE.move_to_end(key)
            return entry[1]
        _INDEX_CACHE.pop(key, None)
        return None


def _cache_put(index_path, stamp, parsed):
    if stamp is None or parsed is None:
        return
    key = os.path.realpath(index_path)
    with _INDEX_CACHE_LOCK:
        _INDEX_CACHE[key] = (stamp, parsed)
        _INDEX_CACHE.move_to_end(key)
        while len(_INDEX_CACHE) > MAX_INDEX_CACHE:
            _INDEX_CACHE.popitem(last=False)


def _cache_drop(index_path):
    with _INDEX_CACHE_LOCK:
        _INDEX_CACHE.pop(os.path.realpath(index_path), None)


def forget_site_cache(site_dir):
    """Remove one saved site's cached index from memory."""
    _cache_drop(os.path.join(os.path.abspath(os.fspath(site_dir)), INDEX_NAME))


def _load_site_index(site_dir):
    """Return a site's current index, build it when missing, and cache it."""
    site_dir = os.path.abspath(site_dir)
    index_path = os.path.join(site_dir, INDEX_NAME)
    stamp = _file_stamp(index_path)
    cached = _cache_get(index_path, stamp)
    if cached is not None:
        return cached
    with _site_lock(site_dir):
        stamp = _file_stamp(index_path)
        cached = _cache_get(index_path, stamp)
        if cached is not None:
            return cached
        before = stamp
        parsed = _read_index_file(index_path) if stamp is not None else None
        if parsed is None:
            try:
                data = build_site_index(site_dir)
            except OSError:
                _cache_drop(index_path)
                return None
            current = _file_stamp(index_path)
            if current != before:
                existing = _read_index_file(index_path)
                if existing is not None:
                    parsed = existing
                    stamp = current
                else:
                    try:
                        _write_index_file(index_path, data)
                    except OSError:
                        _cache_drop(index_path)
                        return None
                    parsed = _parse_index(data)
                    stamp = _file_stamp(index_path)
            else:
                try:
                    _write_index_file(index_path, data)
                except OSError:
                    _cache_drop(index_path)
                    return None
                parsed = _parse_index(data)
                stamp = _file_stamp(index_path)
            if parsed is None or stamp is None:
                _cache_drop(index_path)
                return None
        _cache_put(index_path, stamp, parsed)
        return parsed


def rebuild_library_index(root):
    """Rebuild the page index for every saved site under root."""
    sites = 0
    pages = 0
    failed = []
    for name, site_dir in _saved_site_dirs(root):
        index_path = os.path.join(site_dir, INDEX_NAME)
        try:
            with _site_lock(site_dir):
                data = build_site_index(site_dir)
                _write_index_file(index_path, data)
                parsed = _parse_index(data)
                stamp = _file_stamp(index_path)
                if parsed is not None and stamp is not None:
                    _cache_put(index_path, stamp, parsed)
                else:
                    _cache_drop(index_path)
            sites += 1
            pages += len(data.get("pages") or [])
        except Exception:
            _cache_drop(index_path)
            failed.append(name)
    return {"sites": sites, "pages": pages, "failed": failed}


def _saved_site_dirs(root):
    root = os.path.abspath(os.path.expanduser(str(root or "")))
    found = []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if site_profiles.is_saved_site(entry.path):
                    found.append((entry.name, entry.path))
    except OSError:
        return found
    found.sort(key=lambda item: (item[0].lower(), item[0]))
    return found


def query_terms(query):
    """Split a search query into lowercase terms. Prefix matching is allowed."""
    text = str(query or "").strip().lower()
    if len(text) > MAX_QUERY_CHARS:
        raise ValueError("Search text is too long. Use %d letters or fewer."
                         % MAX_QUERY_CHARS)
    terms = []
    for match in _TOKEN_RE.finditer(text):
        raw = match.group(0)
        if _CJK_RUN_RE.match(raw) and len(raw) > 1:
            pieces = [raw[index:index + 2] for index in range(len(raw) - 1)]
        else:
            pieces = [raw]
        for piece in pieces:
            if len(piece) < MIN_WORD_LENGTH:
                continue
            if piece not in terms:
                terms.append(piece)
            if len(terms) > MAX_QUERY_TOKENS:
                raise ValueError("Use %d words or fewer." % MAX_QUERY_TOKENS)
    if not terms:
        raise ValueError("Type at least 2 letters for each word.")
    return terms


def _compile_terms(terms):
    word_parts = []
    word_regex = {}
    cjk_terms = []
    for term in terms:
        if _CJK_RUN_RE.match(term):
            cjk_terms.append(term)
            continue
        pattern = re.compile(r"(?<![^\W_])%s" % re.escape(term), re.IGNORECASE)
        word_regex[term] = pattern
        word_parts.append(re.escape(term))
    combined = None
    if word_parts:
        combined = re.compile(r"(?<![^\W_])(?:%s)" % "|".join(word_parts),
                              re.IGNORECASE)
    return combined, word_regex, cjk_terms


def _first_match(text, combined, cjk_terms):
    best = -1
    if combined is not None:
        found = combined.search(text)
        if found:
            best = found.start()
    lower = text.lower()
    for term in cjk_terms:
        index = lower.find(term)
        if index >= 0 and (best < 0 or index < best):
            best = index
    return best


def _make_excerpt(text, combined, cjk_terms, limit=EXCERPT_CHARS):
    flat = " ".join(str(text or "").split())
    if len(flat) <= limit:
        return flat
    position = _first_match(flat, combined, cjk_terms)
    start = max(0, position - EXCERPT_BEFORE) if position >= 0 else 0
    end = min(len(flat), start + limit)
    if start > 0:
        space = flat.find(" ", start)
        if space != -1 and space < max(position, start + 1):
            start = space + 1
    if end < len(flat):
        space = flat.rfind(" ", start, end)
        if space > position and space > start:
            end = space
    excerpt = flat[start:end].strip()
    if start > 0:
        excerpt = "…" + excerpt
    if end < len(flat):
        excerpt = excerpt + "…"
    return excerpt


def _marked_parts(text, terms):
    """Split text into plain and marked pieces for safe browser rendering."""
    text = str(text or "")
    if not text or not terms:
        return [{"text": text}] if text else []
    word_terms = [term for term in terms if not _CJK_RUN_RE.match(term)]
    cjk_terms = [term for term in terms if _CJK_RUN_RE.match(term)]
    ranges = []
    for match in _TOKEN_RE.finditer(text):
        raw = match.group(0)
        low = raw.lower()
        start, end = match.span()
        if _CJK_RUN_RE.match(raw):
            for term in cjk_terms:
                index = low.find(term)
                while index != -1:
                    ranges.append((start + index, start + index + len(term)))
                    index = low.find(term, index + 1)
        elif any(low.startswith(term) for term in word_terms):
            ranges.append((start, end))
    ranges.sort()
    merged = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    if not merged:
        return [{"text": text}]
    parts = []
    cursor = 0
    for start, end in merged:
        if start > cursor:
            parts.append({"text": text[cursor:start]})
        parts.append({"text": text[start:end], "mark": True})
        cursor = end
    if cursor < len(text):
        parts.append({"text": text[cursor:]})
    return parts


def _site_candidates(index, terms):
    pages = index["pages"]
    count = len(pages)
    if not count:
        return set(), {}
    words = index["words"]
    sorted_words = index["sorted_words"]
    incomplete = {position for position, page in enumerate(pages)
                  if not page.get("words_complete", True)}
    term_hits = {}
    candidates = None
    for term in terms:
        if (term in STOP_WORDS or len(term) < MIN_WORD_LENGTH
                or len(term) > MAX_WORD_LENGTH):
            known = set()
            scope = set(range(count))
        else:
            low = bisect.bisect_left(sorted_words, term)
            high = bisect.bisect_left(sorted_words, term + "\U0010ffff")
            known = set()
            for word in sorted_words[low:high]:
                known.update(words.get(word) or ())
            scope = set(known)
            scope.update(incomplete)
        term_hits[term] = known
        candidates = scope if candidates is None else (candidates & scope)
        if not candidates:
            return set(), {}
    return candidates, term_hits


def library_search(root, query, limit=MAX_LIBRARY_RESULTS):
    """Search every saved page in every saved site under root."""
    terms = query_terms(query)
    site_list = _saved_site_dirs(root)
    combined, word_regex, cjk_terms = _compile_terms(terms)
    matched = []
    matched_sites = set()
    unindexed = []
    phrase = " ".join(str(query or "").lower().split())
    for site_name, site_dir in site_list:
        index = _load_site_index(site_dir)
        if index is None:
            unindexed.append(site_name)
            continue
        if not index["pages"]:
            continue
        candidates, term_hits = _site_candidates(index, terms)
        for position in sorted(candidates):
            page = index["pages"][position]
            rel = page["path"]
            title = page.get("title") or ""
            body_text = index["texts"].get(rel, "")
            haystack = (title + "\n" + body_text) if title and body_text else (title or body_text)
            haystack_lower = haystack.lower()
            matched_page = True
            for term in terms:
                if position in term_hits[term]:
                    continue
                if term in cjk_terms:
                    if term not in haystack_lower:
                        matched_page = False
                        break
                elif not word_regex[term].search(haystack):
                    matched_page = False
                    break
            if not matched_page:
                continue
            title_lower = title.lower()
            title_hits = 0
            for term in terms:
                if term in cjk_terms:
                    if term in title_lower:
                        title_hits += 1
                elif word_regex[term].search(title):
                    title_hits += 1
            title_all = title_hits == len(terms)
            phrase_hit = bool(" " in phrase and len(phrase) >= 5
                              and phrase in haystack_lower)
            score = (100 if title_all else 0) + 12 * title_hits
            score += 20 if phrase_hit else 0
            display_title = title or rel.rsplit("/", 1)[-1] or rel
            matched_sites.add(site_name)
            matched.append((score, site_name, rel, display_title,
                            page.get("url") or "", body_text))
    matched.sort(key=lambda item: (-item[0], item[1].lower(), item[2]))
    total = len(matched)
    results = []
    for _score, site_name, rel, display_title, url, body_text in matched[
            :max(0, int(limit))]:
        excerpt = _make_excerpt(body_text, combined, cjk_terms)
        results.append({
            "site": site_name,
            "page": rel,
            "title": display_title,
            "url": url,
            "excerpt": excerpt,
            "excerpt_parts": _marked_parts(excerpt, terms),
            "title_parts": _marked_parts(display_title, terms),
        })
    return {
        "ok": True,
        "query": str(query or "").strip(),
        "terms": terms,
        "results": results,
        "total": total,
        "shown": len(results),
        "truncated": total > len(results),
        "sites": len(site_list),
        "matched_sites": len(matched_sites),
        "unindexed": unindexed,
    }


def index_response(root):
    """The word list JSON for the viewer, or a clear 'missing' reply.

    Page text is left out of this reply. The viewer search box needs only
    the word list, so a page does not download its whole text to search it.
    """
    path = os.path.join(os.path.abspath(root), INDEX_NAME)
    data = None
    try:
        with open(path, "rb") as handle:
            raw = handle.read(MAX_INDEX_BYTES + 1)
        if len(raw) > MAX_INDEX_BYTES:
            raise ValueError("index file is too large")
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        data = None
    if (isinstance(data, dict) and isinstance(data.get("pages"), list)
            and isinstance(data.get("words"), dict)):
        payload = dict(data)
        payload.pop("texts", None)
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
