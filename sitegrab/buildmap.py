"""Read routes from the build manifests of common site generators.

Next.js, Vite, VitePress and Docusaurus write a route list into one file.
This module finds those files, reads the route strings, and rejects files,
dynamic placeholders and API or asset paths. It uses only the standard
library.
"""

from __future__ import annotations

import html
import json
import posixpath
import re
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from . import jsparse

# File names that can hold a route list.
_MANIFEST_NAMES = {
    "_buildmanifest.js",
    "_ssgmanifest.js",
    "search-index.json",
    "sitemap.json",
    "hashmap.json",
    "routes.json",
    "routes.js",
    "manifest.json",
    "page-manifest.json",
    "build-manifest.json",
    "prerender-manifest.json",
}

# These files are likely near the start page. A 404 is quiet.
_KNOWN_NAMES = (
    "search-index.json",
    "sitemap.json",
    "hashmap.json",
    ".vite/manifest.json",
    "routes.json",
    "manifest.json",
)

_ROUTE_KEYS = {"url", "u", "path", "route", "href", "permalink", "loc", "page"}
_LIST_KEYS = {"routes", "pages", "urls", "paths", "sortedpages", "links",
              "entries", "items"}

# A route at the site root with one of these prefixes is a file folder.
_ASSET_PREFIXES = (
    "/_next/", "/__next/", "/_nuxt/", "/_astro/", "/.vite/", "/static/",
    "/assets/", "/media/", "/images/", "/img/", "/fonts/", "/files/",
    "/uploads/", "/cdn/", "/dist/", "/build/", "/vendor/", "/pagefind/",
    "/api/", "/wp-content/", "/wp-includes/", "/node_modules/",
)

_BAD_NAMES = {"404", "500", "_app", "_document", "_error"}
_BAD_CHARS = set(" \t\r\n\f\v<>\"'`\\")
_DYNAMIC_CHARS = set("[]{}()*<>:")

_NEXT_DATA_RE = re.compile(
    r"""<script\b(?=[^>]*\bid\s*=\s*["']__NEXT_DATA__["'])[^>]*>(.*?)</script\s*>""",
    re.I | re.S,
)


def is_manifest_url(url):
    """True for a file name that a site generator uses for a route list."""
    path = urlsplit(url or "").path.lower()
    name = posixpath.basename(path)
    if name in _MANIFEST_NAMES:
        return True
    if name.startswith(("routes.", "routes-")) and name.endswith((".js", ".json")):
        return True
    return False


def known_manifest_urls(start_url):
    """Likely manifest addresses near the start page."""
    parts = urlsplit(start_url)
    if not parts.scheme or not parts.netloc:
        return []
    origin = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
    starts = [urljoin(start_url, "./")]
    if not parts.path.endswith("/") and not posixpath.splitext(parts.path)[1]:
        starts.append(urlunsplit((parts.scheme, parts.netloc,
                                  parts.path + "/", "", "")))
    bases = []
    for start_dir in starts:
        base = start_dir
        while len(bases) < 5:
            if base not in bases:
                bases.append(base)
            parent = urljoin(base, "../")
            if parent == base:
                break
            base = parent
        if len(bases) >= 5:
            break
    if origin not in bases:
        bases.append(origin)
    found = []
    for base in bases:
        for name in _KNOWN_NAMES:
            found.append(urljoin(base, name))
    return found


def manifest_hints(base_url, html_text, asset_values):
    """Manifest URLs that one HTML page names, plus the Next.js build files."""
    found = set()
    for value in asset_values or ():
        raw = html.unescape((value or "").strip())
        if not raw:
            continue
        absolute = urljoin(base_url, raw)
        if is_manifest_url(absolute):
            found.add(absolute)
    build_id = next_build_id(html_text)
    if build_id:
        base = urljoin(base_url, "/_next/static/%s/" % quote(build_id, safe=""))
        found.add(base + "_buildManifest.js")
        found.add(base + "_ssgManifest.js")
    return found


def next_build_id(html_text):
    """The build id in a Next.js __NEXT_DATA__ block, if there is one."""
    for match in _NEXT_DATA_RE.finditer(html_text or ""):
        try:
            data = json.loads(match.group(1).strip())
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        build = data.get("buildId")
        if isinstance(build, str) and 0 < len(build) <= 200:
            return build
    return None


def route_base(manifest_url):
    """The folder that relative routes from this manifest use."""
    parts = urlsplit(manifest_url)
    path = parts.path.lower()
    name = posixpath.basename(path)
    if name in ("_buildmanifest.js", "_ssgmanifest.js"):
        base_path = "/"
    elif name == "manifest.json" and "/.vite/" in path:
        base_path = posixpath.dirname(posixpath.dirname(path))
    else:
        base_path = posixpath.dirname(path)
    base_path = (base_path.rstrip("/") or "") + "/"
    return urlunsplit((parts.scheme, parts.netloc, base_path, "", ""))


def routes_from_text(url, text):
    """Return the routes in a manifest file, or an empty list."""
    if not is_manifest_url(url):
        return []
    text = (text or "").lstrip("\ufeff")
    if not text:
        return []
    name = posixpath.basename(urlsplit(url).path).lower()
    found = []
    base = route_base(url)
    try:
        if name.endswith(".json"):
            data = json.loads(text)
            if isinstance(data, str):
                _add(found, _clean_route(data))
            else:
                _walk_json(data, name, found, False, base)
        else:
            for value in jsparse.find_all_strings(text):
                _add(found, _clean_route(value))
    except (TypeError, ValueError, RecursionError):
        return []
    return _unique(found)


def _walk_json(value, name, found, list_strings, base):
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            if key in _ROUTE_KEYS and isinstance(item, str):
                _add(found, _clean_route(item))
            if _is_route_key(key):
                _add(found, _clean_route(key))
            if (_is_html_key(key) and isinstance(item, dict)
                    and _looks_like_build_entry(item)):
                _add(found, _html_route(key, base))
            if name == "hashmap.json" and _is_md_key(key):
                _add(found, _md_route(key, base))
            list_like = key.lower() in _LIST_KEYS
            if list_like and isinstance(item, str):
                _add(found, _clean_route(item))
            _walk_json(item, name, found, list_like, base)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                if list_strings:
                    _add(found, _clean_route(item))
            else:
                _walk_json(item, name, found, False, base)


def _is_route_key(key):
    return key.startswith("/") and not key.startswith("//")


def _is_html_key(key):
    return key.lower().strip().endswith((".html", ".htm"))


def _is_md_key(key):
    return key.lower().strip().endswith((".md", ".mdx"))


def _looks_like_build_entry(item):
    return (isinstance(item, dict)
            and (isinstance(item.get("file"), str)
                 or isinstance(item.get("src"), str)))


def _html_route(key, base):
    raw = (key or "").strip().replace("\\", "/")
    if raw.startswith("./"):
        raw = raw[2:]
    raw = raw.lstrip("/")
    low = raw.lower()
    if not raw:
        return None
    if low == "index.html":
        return base
    if low.endswith("/index.html"):
        raw = raw[:-len("index.html")]
    return _clean_relative(raw)


def _md_route(key, base):
    raw = (key or "").strip().replace("\\", "/")
    if raw.startswith("./"):
        raw = raw[2:]
    raw = raw.lstrip("/")
    ext = posixpath.splitext(raw)[1].lower()
    if ext not in (".md", ".mdx"):
        return None
    stem = raw[:-len(ext)]
    low = stem.lower()
    if not stem:
        return None
    if low == "index":
        return base
    if low.endswith("/index"):
        stem = stem[:-len("/index")] + "/"
    return _clean_relative(stem)


def _clean_route(value):
    raw = (value or "").strip()
    if not raw or len(raw) > 500:
        return None
    if any(ch in _BAD_CHARS for ch in raw):
        return None
    low = raw.lower()
    if low.startswith(("//", "#", "?", "data:", "javascript:", "mailto:",
                       "tel:", "blob:", "about:")):
        return None
    if low.startswith(("http://", "https://")):
        parts = urlsplit(raw)
        if not parts.hostname or parts.query or parts.fragment:
            return None
        if parts.path in ("", "/"):
            return raw
        if not _root_ok(parts.path):
            return None
        return raw
    if not raw.startswith("/"):
        return None
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc or parts.query or parts.fragment:
        return None
    if parts.path == "/":
        return "/"
    if not _root_ok(parts.path):
        return None
    return parts.path


def _clean_relative(value):
    raw = (value or "").strip()
    if not raw or len(raw) > 500:
        return None
    if raw.startswith("./"):
        raw = raw[2:]
    if raw.startswith(("/", "#", "?", "http://", "https://", "//")):
        return None
    if any(ch in _BAD_CHARS for ch in raw):
        return None
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc or parts.query or parts.fragment:
        return None
    if not _segments_ok(parts.path):
        return None
    return raw


def _root_ok(path):
    if not path.startswith("/") or path == "/":
        return False
    low = path.lower()
    if any(low.startswith(prefix) for prefix in _ASSET_PREFIXES):
        return False
    if low.startswith("/_"):
        return False
    return _segments_ok(path[1:])


def _segments_ok(path):
    if not path:
        return False
    segments = path.split("/")
    for index, segment in enumerate(segments):
        if segment == "":
            if index == len(segments) - 1:
                continue
            return False
        if segment in (".", ".."):
            return False
        if any(ch in _BAD_CHARS for ch in segment):
            return False
        if _DYNAMIC_CHARS & set(segment):
            return False
    last = segments[-1] or (segments[-2] if len(segments) > 1 else "")
    last = last.lower()
    if last in _BAD_NAMES:
        return False
    ext = posixpath.splitext(last)[1].lower()
    if ext and ext not in jsparse.PAGE_EXTS:
        return False
    return True


def _add(found, route):
    if route:
        found.append(route)


def _unique(routes):
    seen = set()
    found = []
    for route in routes:
        low = route.lower()
        key = route if low.startswith(("http://", "https://")) else (route.rstrip("/") or "/")
        if key in seen:
            continue
        seen.add(key)
        found.append(route)
    return found
