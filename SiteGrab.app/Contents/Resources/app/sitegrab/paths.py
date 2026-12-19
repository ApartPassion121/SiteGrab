"""Map URLs to safe local paths, and local paths back to links.

The base mapping is pure: the same URL always gives the same file path.
The crawler can add a hash when two names would clash on a disk that
ignores letter case, and keeps those names in the site's marker file.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import tempfile
import unicodedata
from urllib.parse import quote, unquote, urlsplit

# Characters that are illegal in file names on macOS or Windows.
_UNSAFE = re.compile(r'[\\:*?"<>|\x00-\x1f\x7f]')

# Extensions of server-side scripts. Their output is HTML, so save it as .html.
_DYNAMIC_EXT = {
    ".php", ".php3", ".php4", ".php5", ".phtml", ".asp", ".aspx", ".ashx",
    ".jsp", ".jspx", ".cgi", ".pl", ".do", ".action", ".cfm", ".cfml",
    ".shtml", ".stm",
}

MAX_SEGMENT_BYTES = 100


def site_key(url: str) -> str:
    """A folder name for the site, for example 'example.com' or 'localhost_8080'."""
    parts = urlsplit(url)
    host = (parts.hostname or "site").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if port and port not in (80, 443):
        host = "%s_%d" % (host, port)
    host = _UNSAFE.sub("_", host)
    return host or "site"


def _safe_segment(segment: str) -> str:
    segment = _UNSAFE.sub("_", segment)
    segment = segment.strip().rstrip(". ")
    if not segment or segment in (".", ".."):
        segment = "_"
    if len(segment.encode("utf-8")) > MAX_SEGMENT_BYTES:
        stem, ext = posixpath.splitext(segment)
        digest = hashlib.md5(segment.encode("utf-8")).hexdigest()[:10]
        stem = stem[:60]
        ext = ext[:20]
        segment = "%s~%s%s" % (stem, digest, ext)
    return segment


def case_key(rel: str) -> str:
    """A lookup key that treats names as a Mac or Windows disk does."""
    return unicodedata.normalize("NFKC", rel).casefold()


def with_hash(rel: str, digest: str) -> str:
    """Put a short digest before the extension: 'a.html' -> 'a_8f3a.html'."""
    folder, name = posixpath.split(rel)
    stem, ext = posixpath.splitext(name)
    name = "%s_%s%s" % (stem, digest, ext)
    return posixpath.join(folder, name) if folder else name


def url_to_relpath(url: str) -> str:
    """Return a path inside the site folder, with '/' separators.

    '/docs/'            -> 'docs/index.html'
    '/about'            -> 'about.html'
    '/page.php?id=3'    -> 'page.q1a2b3c4.html'
    """
    parts = urlsplit(url)
    path = unquote(parts.path or "/")
    is_dir = path.endswith("/") or path == ""
    segments = [_safe_segment(p) for p in path.split("/") if p not in ("", ".", "..")]
    if not segments:
        is_dir = True
    if is_dir:
        segments.append("index.html")
    else:
        last = segments[-1]
        stem, ext = posixpath.splitext(last)
        if not ext:
            segments[-1] = last + ".html"
        elif ext.lower() in _DYNAMIC_EXT:
            segments[-1] = stem + ".html"
    if parts.query:
        last = segments[-1]
        stem, ext = posixpath.splitext(last)
        digest = hashlib.md5(parts.query.encode("utf-8")).hexdigest()[:8]
        segments[-1] = "%s.q%s%s" % (stem, digest, ext)
    if segments[0] == "_external":
        segments.insert(0, "_site")
    return "/".join(segments)


def external_relpath(url: str) -> str:
    """Path for an off-site file, kept apart in an '_external' folder."""
    rel = url_to_relpath(url)
    if rel.startswith("_external/"):
        rel = "_external_x/" + rel[len("_external/"):]
    return "_external/%s/%s" % (site_key(url), rel)


def href_to(from_rel: str, target_rel: str, fragment: str = "") -> str:
    """A relative link from one saved file to another."""
    base_dir = posixpath.dirname(from_rel)
    target = "/" + target_rel
    rel = posixpath.relpath(target, "/" + base_dir if base_dir else "/")
    if rel == ".":
        rel = posixpath.basename(from_rel) or "."
    href = quote(rel, safe="/~")
    if fragment:
        href += "#" + quote(fragment, safe="!$&'()*+,;=:@/?-_.~")
    return href


def looks_binary(url: str) -> bool:
    """True for a link that is a file, not an HTML page."""
    path = urlsplit(url).path
    ext = posixpath.splitext(path)[1].lower()
    return ext in _BINARY_EXT


MARKER_NAME = ".sitegrab"
MARKER_SETTING_KEYS = ("server", "connection", "relay", "preferred_start", "update",
                       "snapshots")


def marker_settings(marker) -> dict:
    """The site settings kept when SiteGrab writes the marker again."""
    if not isinstance(marker, dict):
        return {}
    kept = {}
    for key in ("server", "connection", "preferred_start"):
        value = str(marker.get(key) or "").strip()
        if value:
            kept[key] = value
    if isinstance(marker.get("relay"), bool):
        kept["relay"] = marker["relay"]
    if isinstance(marker.get("update"), dict):
        kept["update"] = dict(marker["update"])
    if isinstance(marker.get("snapshots"), dict):
        kept["snapshots"] = {
            "enabled": marker["snapshots"].get("enabled") is not False,
        }
    return kept


def write_site_marker(site_dir: str, marker: dict) -> None:
    """Write the marker through a temporary file, replacing it in one step."""
    path = os.path.join(site_dir, MARKER_NAME)
    temp = ""
    try:
        fd, temp = tempfile.mkstemp(prefix=MARKER_NAME + "-", dir=site_dir,
                                    text=True)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(marker, handle, indent=1)
        os.replace(temp, path)
        temp = ""
    except OSError as exc:
        raise ValueError("Cannot save this site's settings: %s" % exc) from exc
    finally:
        if temp:
            try:
                os.unlink(temp)
            except OSError:
                pass


_BINARY_EXT = {
    ".pdf", ".zip", ".gz", ".tgz", ".bz2", ".xz", ".tar", ".7z", ".rar", ".dmg",
    ".exe", ".pkg", ".msi", ".apk", ".jar", ".whl", ".iso", ".bin",
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp",
    ".tif", ".tiff", ".heic", ".psd", ".raw",
    ".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".oga", ".opus",
    ".mp4", ".m4v", ".webm", ".mov", ".avi", ".mkv", ".mpg", ".mpeg",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".css", ".js", ".mjs", ".json", ".map", ".txt", ".csv", ".xml", ".rss",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pages", ".numbers",
    ".key", ".epub", ".mobi", ".ps", ".rtf", ".swf", ".wmv", ".flv",
}
