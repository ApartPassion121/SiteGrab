"""Compressed text snapshots and change reports for saved sites.

Each saved site can keep a small history of its visible page text. Every
finished download or update adds one compressed snapshot, and SiteGrab
compares two snapshots to list pages that were added, removed or changed.
Old snapshots are removed when the site reaches its count or space limit.
Pictures, scripts, styles and page markup are not kept in a snapshot.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import posixpath
import re
import shutil
import tempfile
import time
import uuid
from difflib import SequenceMatcher
from html.parser import HTMLParser

from . import site_profiles

SNAPSHOT_DIR = ".sitegrab-snapshots"
INDEX_NAME = "index.json"
REPORT_NAME = "last-report.json"
SNAPSHOT_VERSION = 1
KEEP_SNAPSHOTS = 5
MAX_PAGE_CHARS = 60000
MAX_SNAPSHOT_CHARS = 1500000
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_SNAPSHOT_PAGES = 5000
MAX_HTML_BYTES = 4 * 1024 * 1024
MAX_READ_BYTES = 12 * 1024 * 1024
MAX_BLOCKS_PER_PAGE = 20
MAX_BLOCK_CHARS = 4000
BLOCK_GAP_WORDS = 6
EXCERPT_CHARS = 220

_ID_RE = re.compile(r"^\d{8}-\d{6}-\d{3}-[0-9a-f]{4}$")
_FILE_RE = re.compile(r"^(\d{8}-\d{6}-\d{3}-[0-9a-f]{4})\.json\.gz$")


class _TextExtractor(HTMLParser):
    """Collect the title and visible body text of an HTML page."""

    SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "canvas"}
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }
    BLOCK_TAGS = {
        "address", "article", "aside", "blockquote", "br", "dd", "details",
        "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure",
        "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header",
        "hr", "li", "main", "nav", "ol", "p", "pre", "section", "summary",
        "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts = []
        self.text_parts = []
        self._stack = []
        self._suppressed = 0
        self._title_depth = 0

    def _hidden(self, attrs):
        values = {}
        for name, value in attrs:
            values[(name or "").lower()] = value
        if "hidden" in values:
            return True
        if str(values.get("aria-hidden") or "").strip().lower() == "true":
            return True
        style = str(values.get("style") or "").replace(" ", "").lower()
        return "display:none" in style or "visibility:hidden" in style

    def _open(self, tag, attrs, self_closing):
        tag = (tag or "").lower()
        suppressed = bool(self._suppressed or tag in self.SKIP_TAGS
                          or self._hidden(attrs))
        if tag in self.BLOCK_TAGS and not suppressed and not self._title_depth:
            self.text_parts.append("\n")
        if self_closing or tag in self.VOID_TAGS:
            return
        title = tag == "title" and not suppressed
        self._stack.append((tag, suppressed, title))
        if suppressed:
            self._suppressed += 1
        if title:
            self._title_depth += 1

    def handle_starttag(self, tag, attrs):
        self._open(tag, attrs, False)

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs, True)

    def handle_endtag(self, tag):
        tag = (tag or "").lower()
        if tag in self.VOID_TAGS:
            return
        index = None
        for position in range(len(self._stack) - 1, -1, -1):
            if self._stack[position][0] == tag:
                index = position
                break
        if index is None:
            return
        for _name, suppressed, title in self._stack[index:]:
            if suppressed:
                self._suppressed -= 1
            if title:
                self._title_depth -= 1
        del self._stack[index:]
        if tag in self.BLOCK_TAGS and not self._suppressed and not self._title_depth:
            self.text_parts.append("\n")

    def handle_data(self, data):
        if self._suppressed:
            return
        if self._title_depth:
            self.title_parts.append(data)
        else:
            self.text_parts.append(data)


def _normalize_space(value):
    return " ".join(str(value or "").split())


def _clean_text(parts):
    raw = "".join(parts).replace("\xa0", " ").replace("\x00", "")
    lines = []
    for line in raw.splitlines():
        cleaned = " ".join(line.split())
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)


def extract_text(html_text):
    """Return (title, visible text) for one HTML page."""
    parser = _TextExtractor()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        pass
    title = _normalize_space("".join(parser.title_parts))[:300]
    return title, _clean_text(parser.text_parts)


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


def _read_json(path, limit=MAX_READ_BYTES):
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        return None
    if len(data) > limit:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _atomic_write(path, data):
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    temporary = "%s.%s.part" % (path, uuid.uuid4().hex)
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def snapshot_dir(site_dir):
    return os.path.join(os.fspath(site_dir), SNAPSHOT_DIR)


def enabled_for_marker(marker):
    """True when this marker allows snapshots. Snapshots are on by default."""
    marker = marker if isinstance(marker, dict) else {}
    value = marker.get("snapshots")
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        return value.get("enabled") is not False
    return True


def snapshots_enabled(site_dir):
    return enabled_for_marker(site_profiles.site_marker(site_dir))


def set_enabled(site_dir, enabled):
    """Keep the snapshot choice in the saved-site marker."""
    with site_profiles.marker_lock():
        marker = site_profiles.site_marker(site_dir)
        marker["snapshots"] = {"enabled": bool(enabled)}
        site_profiles.write_site_marker(site_dir, marker)
    return bool(enabled)


def _failed_pages(site_dir):
    """Saved page paths whose last update found them gone from the site."""
    manifest = _read_json(os.path.join(os.fspath(site_dir), "manifest.json"))
    entries = manifest.get("entries") if isinstance(manifest, dict) else None
    failed = set()
    if not isinstance(entries, dict):
        return failed
    for raw in entries.values():
        if not isinstance(raw, dict):
            continue
        rel = raw.get("local_path")
        if not _safe_rel(rel):
            continue
        if not rel.lower().endswith((".html", ".htm", ".xhtml")):
            continue
        if raw.get("status") == "failed":
            failed.add(rel)
    return failed


def _saved_pages(site_dir, url=""):
    """Visible page files in a saved site, in a stable order."""
    site_dir = os.fspath(site_dir)
    failed = _failed_pages(site_dir)
    marker = site_profiles.site_marker(site_dir)
    url_for_rel = {}
    paths = marker.get("paths")
    if isinstance(paths, dict):
        for address, rel in sorted(paths.items(), key=lambda item: str(item[1])):
            if isinstance(address, str) and _safe_rel(rel):
                url_for_rel.setdefault(rel, address)
    manifest = _read_json(os.path.join(site_dir, "manifest.json"))
    entries = manifest.get("entries") if isinstance(manifest, dict) else None
    if isinstance(entries, dict):
        for address, raw in sorted(entries.items()):
            if not isinstance(raw, dict) or not isinstance(address, str):
                continue
            rel = raw.get("local_path")
            if _safe_rel(rel) and rel.lower().endswith((".html", ".htm", ".xhtml")):
                url_for_rel.setdefault(rel, address)
    found = []
    if not os.path.isdir(site_dir):
        return found
    for root, dirs, names in os.walk(site_dir):
        dirs[:] = sorted(name for name in dirs
                         if not name.startswith(".") and name != "__MACOSX")
        for name in sorted(names):
            if name.startswith("."):
                continue
            if posixpath.splitext(name)[1].lower() not in (".html", ".htm", ".xhtml"):
                continue
            rel = os.path.relpath(os.path.join(root, name), site_dir)
            rel = rel.replace(os.sep, "/")
            if not _safe_rel(rel) or rel.startswith("_external/"):
                continue
            if rel in failed:
                continue
            found.append((rel, url_for_rel.get(rel) or ""))
    found.sort(key=lambda item: item[0])
    return found


def build_snapshot(site_dir, url=""):
    """Read all saved pages and return one text-only snapshot."""
    site_dir = os.fspath(site_dir)
    marker_url = str(site_profiles.site_marker(site_dir).get("url") or "").strip()
    pages = {}
    text_total = 0
    truncated = False
    files = _saved_pages(site_dir, url)
    if len(files) > MAX_SNAPSHOT_PAGES:
        files = files[:MAX_SNAPSHOT_PAGES]
        truncated = True
    for rel, page_url in files:
        try:
            full = os.path.join(site_dir, *rel.split("/"))
            with open(full, "rb") as handle:
                data = handle.read(MAX_HTML_BYTES + 1)
        except OSError:
            continue
        if len(data) > MAX_HTML_BYTES:
            data = data[:MAX_HTML_BYTES]
            truncated = True
        title, text = extract_text(_decode_html(data))
        page_truncated = False
        if len(text) > MAX_PAGE_CHARS:
            text = text[:MAX_PAGE_CHARS]
            page_truncated = True
            truncated = True
        room = max(0, MAX_SNAPSHOT_CHARS - text_total)
        if len(text) > room:
            text = text[:room]
            page_truncated = True
            truncated = True
        text_total += len(text)
        page = {
            "title": title,
            "url": page_url,
            "text": text,
            "truncated": page_truncated,
        }
        pages[rel] = page
    return {
        "version": SNAPSHOT_VERSION,
        "url": str(url or marker_url or ""),
        "pages": pages,
        "page_count": len(pages),
        "chars": text_total,
        "truncated": bool(truncated),
    }


def _snapshot_bytes(payload):
    raw = json.dumps(payload, ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer,
                       compresslevel=9, mtime=0) as handle:
        handle.write(raw)
    return buffer.getvalue()


def _meta_from_payload(payload, size=0):
    return {
        "id": str(payload.get("id") or ""),
        "created": float(payload.get("created") or 0),
        "date": str(payload.get("date") or ""),
        "page_count": int(payload.get("page_count") or 0),
        "chars": int(payload.get("chars") or 0),
        "size": int(size or payload.get("size") or 0),
        "truncated": bool(payload.get("truncated")),
    }


def _normalise_pages(raw_pages):
    pages = {}
    if not isinstance(raw_pages, dict):
        return pages
    for rel, raw in raw_pages.items():
        if not _safe_rel(rel) or not isinstance(raw, dict):
            continue
        text = raw.get("text")
        title = raw.get("title")
        url = raw.get("url")
        pages[rel] = {
            "title": title if isinstance(title, str) else "",
            "url": url if isinstance(url, str) else "",
            "text": text if isinstance(text, str) else "",
            "truncated": bool(raw.get("truncated")),
        }
    return pages


def load_snapshot(site_dir, snapshot_id):
    """Read one compressed snapshot. Raise ValueError if it is bad."""
    snapshot_id = str(snapshot_id or "").strip()
    if not _ID_RE.match(snapshot_id):
        raise ValueError("Choose a saved snapshot date.")
    path = os.path.join(snapshot_dir(site_dir), snapshot_id + ".json.gz")
    try:
        with open(path, "rb") as handle:
            compressed = handle.read(MAX_READ_BYTES + 1)
        if len(compressed) > MAX_READ_BYTES:
            raise ValueError("That snapshot is too large to read.")
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as handle:
            raw = handle.read(MAX_READ_BYTES + 1)
        if len(raw) > MAX_READ_BYTES:
            raise ValueError("That snapshot is too large to read.")
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        if "snapshot is too large" in str(exc):
            raise
        raise ValueError("That saved snapshot cannot be read. Choose another date.") from exc
    except (OSError, EOFError, UnicodeDecodeError):
        raise ValueError("That saved snapshot cannot be read. Choose another date.")
    if not isinstance(data, dict) or not isinstance(data.get("pages"), dict):
        raise ValueError("That saved snapshot cannot be read. Choose another date.")
    payload = dict(data)
    payload["id"] = snapshot_id
    payload["pages"] = _normalise_pages(data.get("pages"))
    payload["page_count"] = len(payload["pages"])
    payload.setdefault("created", 0)
    payload.setdefault("date", "")
    payload.setdefault("url", "")
    payload.setdefault("truncated", False)
    return payload


def _snapshot_meta_for_file(site_dir, snapshot_id, cached=None, size=0):
    if isinstance(cached, dict) and cached.get("id") == snapshot_id:
        meta = _meta_from_payload(cached, size)
        if meta["created"] and meta["date"]:
            return meta
    payload = load_snapshot(site_dir, snapshot_id)
    payload["id"] = snapshot_id
    return _meta_from_payload(payload, size)


def list_snapshots(site_dir):
    """Snapshot details, oldest first. This does not unpack page text."""
    folder = snapshot_dir(site_dir)
    if not os.path.isdir(folder):
        return []
    index = _read_json(os.path.join(folder, INDEX_NAME))
    cached = {}
    if isinstance(index, dict) and isinstance(index.get("snapshots"), list):
        for item in index["snapshots"]:
            if isinstance(item, dict) and _ID_RE.match(str(item.get("id") or "")):
                cached[str(item["id"])] = item
    metas = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    for name in names:
        match = _FILE_RE.match(name)
        if not match:
            continue
        snapshot_id = match.group(1)
        path = os.path.join(folder, name)
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        try:
            meta = _snapshot_meta_for_file(site_dir, snapshot_id,
                                           cached.get(snapshot_id), size)
        except ValueError:
            continue
        metas.append(meta)
    metas.sort(key=lambda item: (item["created"], item["id"]))
    return metas


def _write_index(site_dir, metas):
    folder = snapshot_dir(site_dir)
    os.makedirs(folder, exist_ok=True)
    data = {"version": 1, "snapshots": list(metas)}
    _atomic_write(os.path.join(folder, INDEX_NAME),
                  json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _write_last_report(site_dir, report):
    path = os.path.join(snapshot_dir(site_dir), REPORT_NAME)
    if report is None:
        try:
            os.remove(path)
        except OSError:
            pass
        return
    _atomic_write(path, json.dumps(report, ensure_ascii=False,
                                   separators=(",", ":")).encode("utf-8"))


def _load_last_report(site_dir, metas):
    if len(metas) < 2:
        return None
    data = _read_json(os.path.join(snapshot_dir(site_dir), REPORT_NAME))
    if not isinstance(data, dict):
        return None
    ids = {item["id"] for item in metas}
    old = data.get("from") if isinstance(data.get("from"), dict) else {}
    new = data.get("to") if isinstance(data.get("to"), dict) else {}
    if old.get("id") not in ids or new.get("id") not in ids:
        return None
    if not isinstance(data.get("summary"), dict):
        return None
    return data


def _folder_bytes(folder):
    total = 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total


def _prune(site_dir, metas):
    """Keep the newest snapshots within the count and size limits."""
    metas = sorted(metas, key=lambda item: (item["created"], item["id"]))
    removed = []
    while len(metas) > KEEP_SNAPSHOTS:
        item = metas.pop(0)
        removed.append(item)
    total = sum(int(item.get("size") or 0) for item in metas)
    while len(metas) > 1 and total > MAX_TOTAL_BYTES:
        item = metas.pop(0)
        total -= int(item.get("size") or 0)
        removed.append(item)
    for item in removed:
        try:
            os.remove(os.path.join(snapshot_dir(site_dir), item["id"] + ".json.gz"))
        except OSError:
            pass
    return metas, removed


def capture_site(site_dir, url=""):
    """Save a text snapshot for this site and compare it with the last one."""
    site_dir = os.fspath(site_dir)
    with site_profiles.marker_lock():
        marker = site_profiles.site_marker(site_dir)
        if not enabled_for_marker(marker):
            return {"enabled": False, "saved": False, "snapshot": None,
                    "report": None, "pruned": []}
        existing = list_snapshots(site_dir)
        snapshot = build_snapshot(site_dir, url=url)
        if not snapshot["pages"] and not os.path.isdir(snapshot_dir(site_dir)):
            return {"enabled": True, "saved": False, "snapshot": None,
                    "report": None, "pruned": []}
        if not snapshot["pages"] and not existing:
            return {"enabled": True, "saved": False, "snapshot": None,
                    "report": None, "pruned": []}
        now = time.time()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        millis = int((now - int(now)) * 1000)
        snapshot_id = "%s-%03d-%s" % (stamp, min(999, millis),
                                      uuid.uuid4().hex[:4])
        snapshot["id"] = snapshot_id
        snapshot["created"] = now
        snapshot["date"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        snapshot["url"] = str(url or snapshot.get("url")
                              or marker.get("url") or "").strip()
        data = _snapshot_bytes(snapshot)
        folder = snapshot_dir(site_dir)
        os.makedirs(folder, exist_ok=True)
        _atomic_write(os.path.join(folder, snapshot_id + ".json.gz"), data)
        meta = _meta_from_payload(snapshot, len(data))
        metas = existing + [meta]
        metas.sort(key=lambda item: (item["created"], item["id"]))
        previous = None
        if len(existing) >= 1:
            prior_meta = existing[-1]
            try:
                prior_payload = load_snapshot(site_dir, prior_meta["id"])
                previous = (prior_payload, prior_meta)
            except ValueError:
                previous = None
        kept, removed = _prune(site_dir, metas)
        _write_index(site_dir, kept)
        report = None
        if previous is not None and any(item["id"] == meta["id"] for item in kept):
            report = compare_snapshots(previous[0], snapshot, previous[1], meta,
                                       detailed=False)
            _write_last_report(site_dir, report)
        else:
            _write_last_report(site_dir, None)
        return {
            "enabled": True,
            "saved": True,
            "snapshot": meta,
            "report": report,
            "pruned": [item["id"] for item in removed],
        }


def ensure_baseline(site_dir, url=""):
    """Save a first snapshot before an update of an older saved site."""
    with site_profiles.marker_lock():
        if not snapshots_enabled(site_dir):
            return False
        if list_snapshots(site_dir):
            return False
        result = capture_site(site_dir, url=url)
        return bool(result.get("saved"))


def delete_snapshots(site_dir):
    """Delete all snapshots and reports for one saved site."""
    site_dir = os.fspath(site_dir)
    with site_profiles.marker_lock():
        folder = snapshot_dir(site_dir)
        freed = _folder_bytes(folder)
        count = len(list_snapshots(site_dir))
        if os.path.islink(folder):
            try:
                os.unlink(folder)
            except OSError as exc:
                raise ValueError("Could not delete the snapshots: %s" % exc) from exc
        elif os.path.isdir(folder):
            try:
                shutil.rmtree(folder)
            except OSError as exc:
                raise ValueError("Could not delete the snapshots: %s" % exc) from exc
        return {"freed": freed, "deleted": count}


def site_state(site_dir):
    """Snapshot state and the latest report summary for the report card."""
    site_dir = os.fspath(site_dir)
    with site_profiles.marker_lock():
        marker = site_profiles.site_marker(site_dir)
        enabled = enabled_for_marker(marker)
        metas = list_snapshots(site_dir)
        report = _load_last_report(site_dir, metas)
        if len(metas) >= 2 and report is None:
            try:
                old = load_snapshot(site_dir, metas[-2]["id"])
                new = load_snapshot(site_dir, metas[-1]["id"])
                report = compare_snapshots(old, new, metas[-2], metas[-1],
                                           detailed=False)
                _write_last_report(site_dir, report)
            except ValueError:
                report = None
        return {
            "enabled": enabled,
            "limit": KEEP_SNAPSHOTS,
            "max_bytes": MAX_TOTAL_BYTES,
            "count": len(metas),
            "size": _folder_bytes(snapshot_dir(site_dir)),
            "items": metas,
            "report": report,
        }


def _fallback_title(rel):
    name = posixpath.basename(rel)
    return name or rel


def _excerpt(text, limit=EXCERPT_CHARS):
    flat = _normalize_space(text)
    if len(flat) <= limit:
        return flat
    return flat[:limit].rstrip() + "…"


def _page_ref(rel, page):
    text = str(page.get("text") or "")
    return {
        "path": rel,
        "title": str(page.get("title") or "") or _fallback_title(rel),
        "url": str(page.get("url") or ""),
        "excerpt": _excerpt(text),
    }


def _cut_phrase(value, limit=MAX_BLOCK_CHARS):
    if len(value) <= limit:
        return value
    return value[:limit].rstrip() + "…"


def _text_blocks(old_text, new_text):
    """Return merged word-level changes as old/new phrase pairs."""
    old_tokens = old_text.split()
    new_tokens = new_text.split()
    matcher = SequenceMatcher(None, old_tokens, new_tokens, autojunk=True)
    ranges = []
    current = None
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            if current is not None:
                if i2 - i1 <= BLOCK_GAP_WORDS:
                    current[1] = i2
                    current[3] = j2
                else:
                    ranges.append(tuple(current))
                    current = None
            continue
        if current is None:
            current = [i1, i2, j1, j2]
        else:
            current[1] = i2
            current[3] = j2
    if current is not None:
        ranges.append(tuple(current))
    blocks = []
    for i1, i2, j1, j2 in ranges:
        blocks.append({
            "old": _cut_phrase(" ".join(old_tokens[i1:i2])),
            "new": _cut_phrase(" ".join(new_tokens[j1:j2])),
        })
    return blocks


def compare_snapshots(old_payload, new_payload, old_meta, new_meta, detailed=True):
    """Compare two snapshots. detailed adds old/new text blocks."""
    old_pages = _normalise_pages(old_payload.get("pages"))
    new_pages = _normalise_pages(new_payload.get("pages"))
    old_keys = set(old_pages)
    new_keys = set(new_pages)
    added = [_page_ref(rel, new_pages[rel]) for rel in sorted(new_keys - old_keys)]
    removed = [_page_ref(rel, old_pages[rel]) for rel in sorted(old_keys - new_keys)]
    changed = []
    unchanged = 0
    for rel in sorted(old_keys & new_keys):
        old_page = old_pages[rel]
        new_page = new_pages[rel]
        old_title = _normalize_space(old_page.get("title"))
        new_title = _normalize_space(new_page.get("title"))
        old_text = _normalize_space(old_page.get("text"))
        new_text = _normalize_space(new_page.get("text"))
        title_changed = old_title != new_title
        text_changed = old_text != new_text
        if not title_changed and not text_changed:
            unchanged += 1
            continue
        entry = {
            "path": rel,
            "title": new_title or old_title or _fallback_title(rel),
            "url": str(new_page.get("url") or old_page.get("url") or ""),
            "old_title": old_title if title_changed else "",
            "new_title": new_title if title_changed else "",
            "title_changed": title_changed,
            "text_changed": text_changed,
            "blocks": [],
            "omitted_blocks": 0,
        }
        if detailed and text_changed:
            blocks = _text_blocks(old_text, new_text)
            if len(blocks) > MAX_BLOCKS_PER_PAGE:
                entry["omitted_blocks"] = len(blocks) - MAX_BLOCKS_PER_PAGE
                blocks = blocks[:MAX_BLOCKS_PER_PAGE]
            entry["blocks"] = blocks
        changed.append(entry)
    summary = {
        "added": len(added),
        "removed": len(removed),
        "changed": len(changed),
        "unchanged": unchanged,
    }
    return {
        "version": 1,
        "from": old_meta,
        "to": new_meta,
        "summary": summary,
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged": unchanged,
        "truncated": bool(old_meta.get("truncated") or new_meta.get("truncated")
                          or any(item.get("omitted_blocks") for item in changed)),
    }


def compare_site(site_dir, from_id, to_id, detailed=True):
    """Compare two saved dates for one site. Raise ValueError for bad dates."""
    site_dir = os.fspath(site_dir)
    from_id = str(from_id or "").strip()
    to_id = str(to_id or "").strip()
    if not from_id or not to_id:
        raise ValueError("Choose two saved dates to compare.")
    if from_id == to_id:
        raise ValueError("Choose two different saved dates.")
    with site_profiles.marker_lock():
        metas = {item["id"]: item for item in list_snapshots(site_dir)}
        if from_id not in metas or to_id not in metas:
            raise ValueError("That saved snapshot is no longer there. Choose the dates again.")
        old_meta = metas[from_id]
        new_meta = metas[to_id]
        if (old_meta["created"], old_meta["id"]) > (new_meta["created"], new_meta["id"]):
            raise ValueError("Choose an earlier date in From, or a later date in To.")
        old_payload = load_snapshot(site_dir, from_id)
        new_payload = load_snapshot(site_dir, to_id)
        return compare_snapshots(old_payload, new_payload, old_meta, new_meta,
                                 detailed=detailed)


def brief_report(report):
    """The short report shape kept in a finished update result."""
    if not isinstance(report, dict):
        return {"available": False}
    return {
        "available": True,
        "from": report.get("from") or {},
        "to": report.get("to") or {},
        "summary": dict(report.get("summary") or {}),
    }
