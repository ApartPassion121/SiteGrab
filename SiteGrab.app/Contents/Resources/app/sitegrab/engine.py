"""The download engine: walks a site, saves files and rewrites links."""

from __future__ import annotations

import hashlib
import html as htmlmod
import http.client
import json
import mimetypes
import os
import posixpath
import random
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib import error as urlerror
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.request import Request
from urllib.robotparser import RobotFileParser

from . import buildmap, compression, interactive, jsparse, paths, render, rewrite, servers, sitemaps, tls
from . import search as searchmod

DEFAULT_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                 "AppleWebKit/537.36 (KHTML, like Gecko) "
                 "Chrome/143.0.0.0 Safari/537.36")
DEFAULT_ACCEPT = ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                  "image/avif,image/webp,image/apng,*/*;q=0.8,"
                  "application/signed-exchange;v=b3;q=0.7")
ACCEPT_CSS = "text/css,*/*;q=0.1"
ACCEPT_IMAGE = ("image/avif,image/webp,image/apng,image/svg+xml,image/*,"
                "*/*;q=0.8")
ACCEPT_SCRIPT = "*/*"
ACCEPT_DATA = "application/json,text/plain,*/*"
ACCEPT_TEXT = "text/plain,*/*;q=0.8"
ACCEPT_XML = "application/xml,text/xml,*/*;q=0.8"
ACCEPT_ANY = "*/*"
DEFAULT_ACCEPT_LANGUAGE = render.DEFAULT_ACCEPT_LANGUAGE
DEFAULT_MAX_FILES = 5000
SCRIPT_BASE_DIRS = {
    "assets", "static", "media", "js", "css", "fonts", "models", "libs",
    "draco", "images", "img", "wp-content", "uploads", "cdn", "dist",
    "build", "public", "vendor",
}

# Saved files that can hold a link. Other files are pictures, fonts or media.
LINK_TEXT_EXTS = {".html", ".htm", ".xhtml", ".css", ".js", ".mjs", ".json"}

# Sitemaps are a hint, not a promise. One bad sitemap must not stop a crawl.
SITEMAP_MAX_FILES = 20
SITEMAP_MAX_URLS = 50000
SITEMAP_MAX_BYTES = 25 * 1024 * 1024

# The page picker reads pages for links, then shows a short, useful list.
DISCOVER_MAX_FETCH = 200
DISCOVER_MAX_PAGES = 2000

# Build manifests can list every route. Read a few files, not a crawl.
MANIFEST_MAX_FILES = 40
MANIFEST_MAX_ROUTES = 50000
MANIFEST_MAX_BYTES = 16 * 1024 * 1024

# Each site folder keeps a small file list with HTTP validators.
MANIFEST_NAME = "manifest.json"
MANIFEST_VERSION = 1
MANIFEST_WRITE_SECONDS = 1.0

# A 429 or 503 reply may clear after a wait. A browser check does not.
MAX_RETRY_WAIT = 30.0
RETRY_HTTP_CODES = (429, 503)
RATE_LIMIT_STOP = 25

# A reply that will not get better by itself, such as 404.
_PERMANENT = object()
# A reply that needs a browser check, not a retry.
_CHALLENGE = object()
_MISSING = object()

# A GET to these addresses can change the site or send mail. Scripts name
# them, but SiteGrab must not fetch them.
UNSAFE_PAGE_PARTS = ("/api/", "/ajax/", "/graphql", "/wp-json/", "/cgi-bin/",
                     "/cart/")
UNSAFE_PAGE_NAMES = {
    "login", "logout", "signin", "signout", "signup", "register", "delete",
    "remove", "cancel", "unsubscribe", "subscribe", "checkout", "buy", "cart",
    "order", "submit", "send", "reset",
}


class FetchError(Exception):
    pass


@dataclass
class Options:
    out_root: str
    depth: int = 5
    max_pages: int = 500
    max_files: int = DEFAULT_MAX_FILES
    max_file_mb: int = 200
    threads: int = 8
    delay: float = 0.0
    external: bool = False
    overwrite: bool = False
    include: tuple = ()
    exclude: tuple = ()
    robots: bool = True
    timeout: float = 20.0
    user_agent: str = DEFAULT_AGENT
    sitemap: bool = True
    pick_pages: tuple = ()
    readonly_copy: bool = False
    render_js: bool = False
    render_scroll: bool = False
    render_timeout: float = 30.0
    render_wait: float = 1.0
    cookies_file: str = ""
    browser: str = ""
    interactive: bool = False


@dataclass
class Result:
    site_dir: str
    start_file: str
    site_key: str
    pages: int = 0
    files: int = 0
    bytes: int = 0
    errors: int = 0
    skipped: int = 0
    unchanged: int = 0
    missing: int = 0
    robots_skipped: int = 0
    skip_reasons: dict = field(default_factory=dict)
    seconds: float = 0.0
    stopped: bool = False
    already_saved: bool = False
    error_messages: list = field(default_factory=list)
    skipped_messages: list = field(default_factory=list)
    live_check: dict = field(default_factory=dict)

    def to_dict(self):
        return {
            "site_dir": self.site_dir,
            "start_file": self.start_file,
            "site_key": self.site_key,
            "pages": self.pages,
            "files": self.files,
            "bytes": self.bytes,
            "errors": self.errors,
            "skipped": self.skipped,
            "unchanged": self.unchanged,
            "missing": self.missing,
            "robots_skipped": self.robots_skipped,
            "skip_reasons": dict(self.skip_reasons),
            "skipped_total": sum(int(value or 0)
                                  for value in self.skip_reasons.values()),
            "skip_report": skip_report(self.skip_reasons),
            "seconds": round(self.seconds, 1),
            "stopped": self.stopped,
            "already_saved": self.already_saved,
            "error_messages": list(self.error_messages),
            "skipped_messages": list(self.skipped_messages),
            "live_check": dict(self.live_check),
        }


@dataclass
class Fetched:
    data: bytes
    final_url: str
    mime: str
    charset: str
    etag: str = ""
    last_modified: str = ""
    not_modified: bool = False


def normalize_url(value):
    value = (value or "").strip()
    if not value:
        raise ValueError("Enter a website address, for example https://example.com")
    if re.search(r"\s", value):
        raise ValueError("That address has a space in it. Check it and try again.")
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https"):
        raise ValueError("Only http and https addresses work in SiteGrab.")
    host = parts.hostname or ""
    if not host or not re.match(r"^[A-Za-z0-9._~:-]+$", host):
        raise ValueError("That address has no website name in it.")
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


def clean_url(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


def _page_section(url):
    """The section name for a page, such as '/docs/' or '/'."""
    path = urlsplit(url).path or "/"
    parts = [part for part in path.split("/") if part]
    if len(parts) >= 2 or (len(parts) == 1 and path.endswith("/")):
        return "/" + parts[0] + "/"
    return "/"


_LINK_SCHEME_PREFIXES = ("javascript:", "mailto:", "tel:", "sms:", "data:",
                         "blob:", "about:", "file:", "ftp:", "irc:",
                         "whatsapp:", "chrome:")


def is_unsafe_page(url):
    """True for a script address that a GET can act on."""
    path = urlsplit(url).path.lower()
    if any(part in path for part in UNSAFE_PAGE_PARTS):
        return True
    last = posixpath.basename(path.rstrip("/"))
    return posixpath.splitext(last)[0] in UNSAFE_PAGE_NAMES


def is_safe_page_url(url):
    """True for a page address that is safe to pick and download as a page."""
    return not is_unsafe_page(url) and not paths.looks_binary(url)


def _link_target(value, base_url):
    """The clean URL and absolute URL for a page link, or None."""
    value = (value or "").strip()
    if not value or value.startswith("#"):
        return None
    if value.lower().startswith(_LINK_SCHEME_PREFIXES):
        return None
    try:
        absolute = urljoin(base_url, value)
    except ValueError:
        return None
    if urlsplit(absolute).scheme not in ("http", "https"):
        return None
    return clean_url(absolute), absolute


def _clean_agent(value):
    """A safe single-line name for the User-Agent header."""
    text = " ".join(str(value or "").split())
    text = text.encode("latin-1", "replace").decode("latin-1").strip()
    return text[:400] or DEFAULT_AGENT


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg",
              ".ico", ".bmp"}
_TEXT_EXTS = {".txt", ".md", ".csv", ".vtt", ".srt"}


def _accept_for(url):
    """The Accept header that a browser uses for this kind of file."""
    ext = posixpath.splitext(urlsplit(url).path)[1].lower()
    if ext == ".css":
        return ACCEPT_CSS
    if ext in _IMAGE_EXTS:
        return ACCEPT_IMAGE
    if ext in (".js", ".mjs", ".cjs"):
        return ACCEPT_SCRIPT
    if ext in (".json", ".map", ".webmanifest"):
        return ACCEPT_DATA
    if ext in (".xml", ".rss", ".atom"):
        return ACCEPT_XML
    if ext in _TEXT_EXTS:
        return ACCEPT_TEXT
    if not ext or ext in jsparse.PAGE_EXTS:
        return DEFAULT_ACCEPT
    return ACCEPT_ANY


def _same_origin(first, second):
    """True for the same scheme, host and port (the browser Referer rule)."""
    a = urlsplit(first)
    b = urlsplit(second)

    def origin_port(parts):
        try:
            return parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            return None

    return (a.scheme.lower() == b.scheme.lower()
            and (a.hostname or "").lower() == (b.hostname or "").lower()
            and origin_port(a) == origin_port(b))


def _bare_host(host):
    return host[4:] if host.startswith("www.") else host


def is_same_host(first, second):
    host_a = (urlsplit(first).hostname or "").lower()
    host_b = (urlsplit(second).hostname or "").lower()
    return bool(host_a) and bool(host_b) and _bare_host(host_a) == _bare_host(host_b)


def _mime_of(headers, url):
    raw = headers.get("Content-Type", "") or ""
    mime = raw.split(";")[0].strip().lower()
    charset = ""
    match = re.search(r"charset\s*=\s*['\"]?([\w.-]+)", raw, re.I)
    if match:
        charset = match.group(1)
    if mime in ("", "application/octet-stream", "binary/octet-stream"):
        guess = mimetypes.guess_type(url)[0]
        if guess:
            mime = guess
        else:
            path = urlsplit(url).path
            if path.endswith("/") or "." not in posixpath.basename(path):
                mime = "text/html"
            else:
                mime = "application/octet-stream"
    return mime, charset


def decode_text(data, charset=""):
    if charset:
        try:
            return data.decode(charset, "replace")
        except LookupError:
            pass
    head = data[:4096]
    match = re.search(rb"""charset\s*=\s*["']?([A-Za-z0-9._-]+)""", head, re.I)
    if match:
        try:
            return data.decode(match.group(1).decode("ascii", "ignore"), "replace")
        except LookupError:
            pass
    for encoding in ("utf-8", "windows-1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _plain_relative(value):
    return (bool(value) and not value.startswith(("./", "../", "/", "//"))
            and "://" not in value)


def missing_message(count):
    """Say how many links from an earlier run are still absent."""
    if count == 1:
        return "1 link from an earlier run is still missing."
    return "%d links from an earlier run are still missing." % count


def skip_report(reasons):
    """A short end report for skipped links and the reasons."""
    total = 0
    parts = []
    for reason, count in (reasons or {}).items():
        try:
            number = int(count or 0)
        except (TypeError, ValueError):
            continue
        if number > 0:
            total += number
            parts.append("%d %s" % (number, reason))
    if total == 0:
        return "Skipped 0."
    return "Skipped %d: %s." % (total, "; ".join(parts))


def _permanent_http(code):
    return 400 <= code < 500 and code not in (408, 429)


def _retry_after_seconds(headers, fallback=1.0):
    """Read Retry-After as seconds or an HTTP date, with a short cap."""
    try:
        value = (headers.get("Retry-After") or "").strip()
    except (AttributeError, TypeError):
        value = ""
    if not value:
        wait = float(fallback)
    elif value.isdigit():
        wait = float(value)
    else:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            when = None
        if when is None:
            wait = float(fallback)
        else:
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            wait = when.timestamp() - time.time()
    return max(0.0, min(wait, MAX_RETRY_WAIT))


def _challenge_reason(exc):
    """A short reason when a reply is a browser check, not a rate limit."""
    headers = getattr(exc, "headers", None)
    if headers is None:
        return ""
    try:
        mitigated = (headers.get("x-vercel-mitigated") or "").strip().lower()
        token = (headers.get("x-vercel-challenge-token") or "").strip()
    except AttributeError:
        return ""
    if mitigated == "challenge" or token:
        return "Vercel browser check"
    return ""


def _close_http_error(exc):
    try:
        exc.close()
    except (OSError, ValueError):
        pass


def human_size(size):
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return "%d B" % int(value)
            return "%.1f %s" % (value, unit)
        value /= 1024.0
    return "%.1f TB" % value


def _is_html(mime):
    return mime in ("text/html", "application/xhtml+xml")


def _is_css(mime):
    return mime in ("text/css",) or mime.startswith("text/css")


def _is_js(mime):
    return mime in (
        "text/javascript", "application/javascript", "application/x-javascript",
        "text/ecmascript", "application/ecmascript", "text/jsx", "application/jsx",
    )


class Crawler:
    """Download one site into Options.out_root/<site name>."""

    def __init__(self, start_url, options, on_event=None):
        self.start_url = normalize_url(start_url)
        self.opt = options
        self.opt.user_agent = _clean_agent(getattr(options, "user_agent", DEFAULT_AGENT))
        self.on_event = on_event
        self.site_key = paths.site_key(self.start_url)
        self.site_dir = os.path.join(os.path.abspath(os.path.expanduser(options.out_root)),
                                     self.site_key)
        self._include = [re.compile(p) for p in options.include if p.strip()]
        self._exclude = [re.compile(p) for p in options.exclude if p.strip()]
        picked = []
        for item in getattr(options, "pick_pages", ()) or ():
            try:
                target = clean_url(normalize_url(str(item)))
            except ValueError:
                continue
            if target not in picked:
                picked.append(target)
        self._pick_pages = tuple(picked)
        self._pick_set = set(picked)
        self._readonly = bool(getattr(options, "readonly_copy", False))
        self._lock = threading.RLock()
        self._emit_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread_local = threading.local()

        self._claimed = set()
        self._reserved_owner = object()  # an internal file name
        self._disk_owner = object()      # a name that was on disk before this run
        self._paths = {}       # URL -> the file path it owns
        self._path_keys = {    # case-folded path -> the URL that owns it
            paths.case_key(".sitegrab"): self._reserved_owner,
            paths.case_key(MANIFEST_NAME): self._reserved_owner,
            paths.case_key(searchmod.INDEX_NAME): self._reserved_owner,
        }
        self._search = searchmod.SearchIndex(self.site_dir)
        self._search_warned = False
        self._manifest = {}
        self._manifest_lock = threading.RLock()
        self._manifest_io_lock = threading.Lock()
        self._manifest_last_write = 0.0
        self._seed_depths = {}
        self._script_bases = []
        self._script_page_urls = set()
        self._manifest_urls = set()
        self.pages_claimed = 0
        self.pages_saved = 0
        self.files_saved = 0
        self.bytes_saved = 0
        self.errors = 0
        self.skipped = 0
        self.unchanged = 0
        self.missing = 0
        self.robots_skipped = 0
        self.limit_pages_skipped = 0
        self.limit_files_skipped = 0
        self._error_messages = []
        self._skipped_messages = []
        self._limit_pages = False
        self._limit_files = False
        self._robots = None
        self._robots_blocked = False
        self._robots_seen = set()
        self._robots_sitemaps = []
        self._referers = {}
        self._page_bases = {}
        self._wide_trust = False
        self._exercise_endpoints = set()
        self._request_lock = threading.Lock()
        self._next_request_at = 0.0
        self._rate_limit_errors = 0
        self._rate_limit_notice = False
        self._prefetched = {}
        self._start_blocked = False
        self.renderer = None
        self._render_saved = set()

    # ---- public API -------------------------------------------------

    def stop(self):
        self._stop_event.set()

    def run(self):
        started = time.time()
        if self.opt.render_js:
            self._start_renderer()
        try:
            return self._run(started)
        finally:
            self._stop_renderer()

    def _start_renderer(self):
        try:
            self.renderer = render.Renderer(
                browser_path=self.opt.browser,
                timeout=self.opt.render_timeout,
                idle=self.opt.render_wait,
                cookies_file=self.opt.cookies_file,
                start_url=self.start_url,
                on_log=self._log,
                max_file_mb=self.opt.max_file_mb,
                user_agent=self.opt.user_agent,
                scroll=self.opt.render_scroll,
            )
            self.renderer.start()
        except (render.RenderError, ValueError) as exc:
            if self.renderer is not None:
                self.renderer.close()
            self.renderer = None
            raise RuntimeError(str(exc)) from exc
        if self.opt.render_scroll:
            self._log("info", "Pages render in Chrome and scroll to load "
                              "content that appears on scroll.")
        else:
            self._log("info", "Pages render in Chrome. Page scripts run before saving.")

    def _stop_renderer(self):
        renderer = self.renderer
        self.renderer = None
        if renderer is not None:
            renderer.close()

    def _run(self, started):
        try:
            os.makedirs(self.site_dir, exist_ok=True)
        except OSError as exc:
            raise RuntimeError("Cannot create the folder %s: %s" % (self.site_dir, exc)) from exc
        for loader in (self._load_saved_paths, self._load_manifest):
            try:
                loader()
            except Exception:  # an old file list must never stop a download
                pass
        try:
            self._search.load()
        except Exception as exc:  # an old word list is only a hint
            self._log("warn", "Could not read the saved word list: %s" % exc)
        self._emit({"type": "start", "url": self.start_url, "site_dir": self.site_dir})
        self._log("info", "Saving %s" % self.start_url)
        self._log("info", "Compression: %s." % compression.ACCEPT_ENCODING)
        self._load_robots()
        depth = 0
        assets = []
        if self._pick_pages:
            frontier = []
            for url in self._pick_pages:
                if self._claim(url, True):
                    frontier.append(url)
        else:
            self._claim(self.start_url, True)
            self._prefetch_start()
            frontier = [self.start_url]
            if not self._start_blocked:
                try:
                    known_pages, known_assets = self._seed_known()
                except Exception as exc:
                    self._log("warn", "Could not read the saved file list: %s" % exc)
                    known_pages, known_assets = [], []
                frontier.extend(known_pages)
                try:
                    frontier.extend(self._sitemap_pages())
                except Exception as exc:  # a sitemap is only a hint
                    self._log("warn", "Could not read the sitemap: %s" % exc)
                assets = list(known_assets)
        try:
            while (not self._start_blocked and frontier
                   and depth <= self.opt.depth and not self._stop_event.is_set()):
                children, found_assets = self._page_round(frontier, depth)
                assets.extend(found_assets)
                if self._stop_event.is_set():
                    break
                self._asset_rounds(assets)
                assets = []
                frontier = children
                depth += 1
        except KeyboardInterrupt:
            self._stop_event.set()
            self._log("warn", "Stopped from the keyboard.")
        except Exception as exc:  # keep the partial download usable
            self._record_error(self.start_url, "crawler stopped: %s" % exc)
        finally:
            if (not self._start_blocked and not self._stop_event.is_set()
                    and not self._readonly):
                try:
                    self._manifest_pass()
                except Exception as exc:  # the rest of the copy still works
                    self._log("warn", "Could not read the build manifests: %s" % exc)
                try:
                    self._script_page_pass()
                except Exception as exc:  # the rest of the copy still works
                    self._log("warn", "Could not save the pages that scripts or "
                                      "manifests name: %s" % exc)
                try:
                    self._hash_link_pass()
                except Exception as exc:  # links stay as hashes, the copy still works
                    self._log("warn", "Could not make all hash links local: %s" % exc)
                try:
                    self._local_link_pass()
                except Exception as exc:  # links stay online, the copy still works
                    self._log("warn", "Could not make all links local: %s" % exc)
            if not self._readonly:
                try:
                    self._reserve_script_pages()
                except Exception as exc:  # a resume is a hint, not a failure
                    self._log("warn", "Could not record all pages that scripts "
                                      "or manifests name: %s" % exc)
            marker_path = os.path.join(self.site_dir, ".sitegrab")
            try:
                old_marker = {}
                try:
                    with open(marker_path, encoding="utf-8") as handle:
                        old_marker = json.load(handle)
                except (OSError, ValueError):
                    old_marker = {}
                with open(marker_path, "w", encoding="utf-8") as handle:
                    with self._lock:
                        saved_paths = dict(self._paths)
                    marker = {
                        "url": self.start_url,
                        "start": self._chosen_start_rel(),
                        "date": time.strftime("%Y-%m-%d %H:%M"),
                        "paths": saved_paths,
                    }
                    if self._readonly:
                        marker["read_only"] = True
                    if isinstance(old_marker, dict):
                        for keep in ("server", "connection"):
                            previous = str(old_marker.get(keep) or "").strip()
                            if previous:
                                marker[keep] = previous
                        if isinstance(old_marker.get("relay"), bool):
                            marker["relay"] = old_marker["relay"]
                    json.dump(marker, handle, indent=1)
            except OSError:
                pass
            try:
                self._flush_manifest(force=True)
            except Exception:
                pass
            try:
                self._search.add_missing()
            except Exception as exc:
                self._log("warn", "Could not add saved pages to the word list: %s" % exc)
            try:
                self._search.write(force=True)
            except Exception as exc:
                if not self._search_warned:
                    self._search_warned = True
                    self._log("warn", "Could not write the search word list: %s" % exc)

        start_rel = self._chosen_start_rel()
        start_file = self._abs_path(start_rel) if start_rel else ""
        if start_file and not os.path.exists(start_file):
            start_file = ""
        live_check = {"hint": servers.CHECK_HINT, "live_requests": [],
                      "needs_live": False, "reason": ""}
        if self.site_dir and os.path.isdir(self.site_dir):
            try:
                check = servers.recommend(self.site_dir)
                live_check = {
                    "hint": check.get("hint") or servers.CHECK_HINT,
                    "live_requests": list(check.get("live_requests") or []),
                    "needs_live": bool(check.get("needs_live")),
                    "reason": check.get("reason") or "",
                }
            except (OSError, ValueError):
                pass
        skip_reasons = {}
        if self.robots_skipped:
            skip_reasons["blocked by robots.txt"] = self.robots_skipped
        if self.skipped:
            skip_reasons["blocked by a browser check"] = self.skipped
        if self.limit_pages_skipped:
            skip_reasons["past the page limit"] = self.limit_pages_skipped
        if self.limit_files_skipped:
            skip_reasons["past the file limit"] = self.limit_files_skipped
        result = Result(
            site_dir=self.site_dir,
            start_file=start_file,
            site_key=self.site_key,
            pages=self.pages_saved,
            files=self.files_saved,
            bytes=self.bytes_saved,
            errors=self.errors,
            skipped=self.skipped,
            unchanged=self.unchanged,
            missing=self.missing,
            robots_skipped=self.robots_skipped,
            skip_reasons=skip_reasons,
            seconds=time.time() - started,
            stopped=self._stop_event.is_set(),
            already_saved=(self.pages_saved == 0 and self.files_saved == 0
                           and self.unchanged > 0 and self.errors == 0
                           and not self._stop_event.is_set()),
            error_messages=list(self._error_messages),
            skipped_messages=list(self._skipped_messages),
            live_check=live_check,
        )
        if result.stopped:
            self._log("warn", "Stopped. Partial download kept.")
        elif result.already_saved:
            self._log("info", "Up to date: checked %d files and none changed."
                              % result.unchanged)
        elif self.pages_saved == 0 and self.files_saved == 0:
            self._log("error", "No pages were saved. Check the address and the log.")
        if result.robots_skipped and self.opt.robots:
            self._log("warn", "%d links were blocked by robots.txt. "
                              "Use --ignore-robots only if you have permission."
                      % result.robots_skipped)
        if result.skipped:
            self._log("warn", "Skipped %d file%s because the site needs a browser check."
                      % (result.skipped, "" if result.skipped == 1 else "s"))
        self._emit({"type": "done", "result": result.to_dict()})
        return result

    # ---- events and counters ----------------------------------------

    def _emit(self, event):
        if self.on_event is None:
            return
        with self._emit_lock:
            try:
                self.on_event(event)
            except Exception:
                pass

    def _log(self, level, message):
        self._emit({"type": "log", "level": level, "message": message})

    def _progress(self, url=""):
        self._emit({
            "type": "progress",
            "pages": self.pages_saved,
            "files": self.files_saved,
            "bytes": self.bytes_saved,
            "errors": self.errors,
            "url": url,
        })

    def _record_error(self, url, message):
        with self._lock:
            self.errors += 1
            if len(self._error_messages) < 40:
                self._error_messages.append("%s: %s" % (url, message))
        self._log("error", "%s — %s" % (url, message))
        self._progress(url)

    def _record_skipped(self, url, reason):
        with self._lock:
            if len(self._skipped_messages) >= 40:
                return
            text = "%s — %s" % (url, reason)
            if text not in self._skipped_messages:
                self._skipped_messages.append(text)

    # ---- scope, limits, robots --------------------------------------

    def _plain_rel(self, url):
        if is_same_host(url, self.start_url):
            return paths.url_to_relpath(url)
        return paths.external_relpath(url)

    def _target_rel(self, url):
        """The file path for a URL. A claimed URL keeps the path it was given."""
        with self._lock:
            rel = self._paths.get(url)
            if rel is not None:
                return rel
        return self._plain_rel(url)

    def _chosen_start_rel(self):
        """The first file to open: the start page, or the first picked page."""
        if not self._pick_pages:
            return self._target_rel(self.start_url)
        start_clean = clean_url(self.start_url)
        picked = list(self._pick_pages)
        if start_clean in self._pick_set:
            picked = [start_clean] + [url for url in picked if url != start_clean]
        with self._lock:
            saved_paths = dict(self._paths)
        for url in picked:
            rel = saved_paths.get(url)
            if rel and os.path.exists(self._abs_path(rel)):
                return rel
        return ""

    def _url_rel(self, url):
        """The saved path for a URL, or None if another URL owns that name."""
        with self._lock:
            rel = self._paths.get(url)
            if rel is not None:
                return rel
            plain = self._plain_rel(url)
            owner = self._path_keys.get(paths.case_key(plain))
            if owner is not None and owner != url:
                return None
            return plain

    def _exact_file(self, rel):
        """True when this exact name, with this letter case, is in the folder."""
        path = self._abs_path(rel)
        try:
            return os.path.basename(path) in os.listdir(os.path.dirname(path))
        except OSError:
            return False

    def _safe_rel(self, rel):
        """True for a path that stays inside the site folder."""
        rel = rel.strip()
        return bool(rel and rel not in (".", "..") and "\x00" not in rel
                    and rel == posixpath.normpath(rel)
                    and not rel.startswith(("/", "\\", "../"))
                    and "/../" not in rel and "\\" not in rel)

    def _load_saved_paths(self):
        """Reuse names from an earlier run, and protect files already present."""
        marker = os.path.join(self.site_dir, ".sitegrab")
        try:
            with open(marker, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        saved = data.get("paths") if isinstance(data, dict) else None
        if isinstance(saved, dict):
            for url, rel in saved.items():
                if not isinstance(url, str) or not isinstance(rel, str):
                    continue
                rel = rel.strip()
                if not self._safe_rel(rel):
                    continue
                key = paths.case_key(rel)
                with self._lock:
                    if not key or url in self._paths or key in self._path_keys:
                        continue
                    self._paths[url] = rel
                    self._path_keys[key] = url
        for root, dirs, names in os.walk(self.site_dir):
            dirs[:] = [name for name in dirs if not name.startswith(".")]
            for name in names:
                if (name in (".sitegrab", MANIFEST_NAME, searchmod.INDEX_NAME)
                        or name.endswith(".part")):
                    continue
                rel = os.path.relpath(os.path.join(root, name), self.site_dir)
                rel = rel.replace(os.sep, "/")
                key = paths.case_key(rel)
                with self._lock:
                    if key:
                        self._path_keys.setdefault(key, self._disk_owner)

    def _load_manifest(self):
        """Read the saved file list and its HTTP validators."""
        path = os.path.join(self.site_dir, MANIFEST_NAME)
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            return
        missing = 0
        for url, raw in entries.items():
            if not isinstance(url, str) or not isinstance(raw, dict):
                continue
            rel = raw.get("local_path")
            if not isinstance(rel, str) or not self._safe_rel(rel):
                continue
            status = raw.get("status")
            if status not in ("complete", "pending", "failed"):
                continue
            kind = raw.get("kind")
            if kind not in ("page", "file"):
                kind = "page" if rel.lower().endswith((".html", ".htm", ".xhtml")) else "file"
            entry = {"local_path": rel, "status": status, "kind": kind}
            etag = raw.get("etag")
            if isinstance(etag, str) and etag:
                entry["etag"] = etag
            last_modified = raw.get("last_modified")
            if isinstance(last_modified, str) and last_modified:
                entry["last_modified"] = last_modified
            depth = raw.get("depth")
            if isinstance(depth, int) and depth >= 0:
                entry["depth"] = depth
            if status == "complete" and not os.path.isfile(self._abs_path(rel)):
                entry["status"] = "pending"
            if status == "failed" and not os.path.isfile(self._abs_path(rel)):
                missing += 1
            with self._manifest_lock:
                self._manifest[url] = entry
            key = paths.case_key(rel)
            with self._lock:
                owner = self._path_keys.get(key)
                if (key and url not in self._paths
                        and (owner is None or owner is self._disk_owner)):
                    self._paths[url] = rel
                    self._path_keys[key] = url
        with self._manifest_lock:
            self.missing = missing

    def _manifest_entry(self, url):
        with self._manifest_lock:
            entry = self._manifest.get(url)
            return dict(entry) if entry else None

    def _record_unchanged(self, url, rel):
        with self._lock:
            self.unchanged += 1
        self._log("skip", "%s (not changed)" % rel)

    def _note_manifest_claim(self, url, rel, is_page):
        kind = "page" if is_page else "file"
        with self._manifest_lock:
            entry = self._manifest.get(url)
            if entry is None:
                self._manifest[url] = {"local_path": rel, "status": "pending",
                                       "kind": kind}
            else:
                entry["local_path"] = rel
                if entry.get("kind") not in ("page", "file"):
                    entry["kind"] = kind
        self._flush_manifest()

    def _mark_complete(self, url, rel, fetched, is_page, depth=None):
        with self._manifest_lock:
            entry = self._manifest.setdefault(url, {})
            entry["local_path"] = rel
            entry["status"] = "complete"
            entry["kind"] = "page" if is_page else "file"
            if depth is not None:
                entry["depth"] = depth
            if fetched is not None:
                entry["etag"] = fetched.etag
                entry["last_modified"] = fetched.last_modified
        self._flush_manifest()

    def _mark_not_modified(self, url, rel, fetched):
        with self._manifest_lock:
            entry = self._manifest.setdefault(url, {})
            entry["local_path"] = rel
            entry["status"] = "complete"
            if fetched.etag:
                entry["etag"] = fetched.etag
            if fetched.last_modified:
                entry["last_modified"] = fetched.last_modified
        self._flush_manifest()

    def _mark_failed(self, url, rel):
        with self._manifest_lock:
            entry = self._manifest.setdefault(url, {})
            entry["local_path"] = rel
            entry["status"] = "failed"
            entry.pop("etag", None)
            entry.pop("last_modified", None)
        self._flush_manifest()

    def _flush_manifest(self, force=False):
        now = time.monotonic()
        with self._manifest_io_lock:
            with self._manifest_lock:
                if not force and now - self._manifest_last_write < MANIFEST_WRITE_SECONDS:
                    return
                self._manifest_last_write = now
                data = {
                    "version": MANIFEST_VERSION,
                    "url": self.start_url,
                    "updated": time.strftime("%Y-%m-%d %H:%M"),
                    "entries": {url: dict(entry)
                                for url, entry in self._manifest.items()},
                }
            path = os.path.join(self.site_dir, MANIFEST_NAME)
            temporary = "%s.%s.part" % (path, uuid.uuid4().hex)
            try:
                with open(temporary, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, indent=1, sort_keys=True)
                os.replace(temporary, path)
            except OSError:
                try:
                    if os.path.exists(temporary):
                        os.remove(temporary)
                except OSError:
                    pass

    def _seed_known(self):
        """Claim saved pages and files so a later run can check them."""
        if self.opt.overwrite:
            return [], []
        pages = []
        assets = []
        with self._manifest_lock:
            items = [(url, dict(entry)) for url, entry in self._manifest.items()]
        items.sort(key=lambda item: (item[1].get("status") != "pending",
                                     item[1].get("depth") or 0, item[0]))
        for url, entry in items:
            if "#" in url:
                continue  # a hash route is rendered with its own page
            if buildmap.is_manifest_url(url):
                self._note_manifest_url(url)
            if url == self.start_url:
                continue
            status = entry.get("status")
            if status not in ("complete", "pending"):
                continue
            if entry.get("kind") == "file":
                if not self._robots_ok(url):
                    self._note_robots_block(url)
                    continue
                if self._claim(url, False):
                    assets.append(url)
                continue
            if self.opt.depth < 1 and status != "pending":
                continue
            depth = entry.get("depth")
            if not isinstance(depth, int):
                depth = 0
            if entry.get("status") == "complete" and depth > self.opt.depth:
                continue
            if not self._allowed(url, True):
                continue
            if not self._robots_ok(url):
                self._note_robots_block(url)
                continue
            if self._claim(url, True):
                pages.append(url)
                self._seed_depths[url] = depth
        return pages, assets

    def _new_rel(self, url):
        """Pick a path that a Mac or Windows disk keeps apart. Hold the lock."""
        plain = self._plain_rel(url)
        key = paths.case_key(plain)
        owner = self._path_keys.get(key)
        if owner is None or owner == url:
            self._path_keys[key] = url
            return plain, plain
        if (owner is self._disk_owner and owner is not self._reserved_owner
                and self._exact_file(plain)):
            self._path_keys[key] = url
            return plain, plain
        digest = hashlib.sha256(clean_url(url).encode("utf-8")).hexdigest()
        for length in (8, 12, 16, 32, 64):
            candidate = paths.with_hash(plain, digest[:length])
            candidate_key = paths.case_key(candidate)
            if candidate_key not in self._path_keys:
                self._path_keys[candidate_key] = url
                return candidate, plain
        count = 2  # a full SHA-256 match is practically impossible
        while True:
            candidate = paths.with_hash(plain, "%s-%d" % (digest, count))
            candidate_key = paths.case_key(candidate)
            if candidate_key not in self._path_keys:
                self._path_keys[candidate_key] = url
                return candidate, plain
            count += 1

    def _abs_path(self, rel):
        return os.path.join(self.site_dir, *rel.split("/"))

    def _allowed(self, url, is_page=True):
        """Filters gate page links. Assets follow the pages that use them."""
        if not is_page:
            return True
        if self._pick_set:
            return url in self._pick_set
        for pattern in self._exclude:
            if pattern.search(url):
                return False
        if self._include:
            for pattern in self._include:
                if pattern.search(url):
                    return True
            return False
        return True

    def _is_claimed(self, url):
        with self._lock:
            return url in self._claimed

    def _claim(self, url, is_page):
        with self._lock:
            if url in self._claimed:
                return False
            if is_page:
                if self.pages_claimed >= self.opt.max_pages:
                    self.limit_pages_skipped += 1
                    self._record_skipped(url, "past the page limit")
                    if not self._limit_pages:
                        self._limit_pages = True
                        self._log("warn", "Page limit reached (%d). Increase it with --pages."
                                  % self.opt.max_pages)
                    return False
                self.pages_claimed += 1
            elif len(self._claimed) >= self.opt.max_files:
                self.limit_files_skipped += 1
                self._record_skipped(url, "past the file limit")
                if not self._limit_files:
                    self._limit_files = True
                    self._log("warn", "File limit reached (%d). Increase it with --max-files."
                              % self.opt.max_files)
                return False
            rel = self._paths.get(url)
            if rel is not None:
                plain = None  # the name came from an earlier run
            else:
                rel, plain = self._new_rel(url)
            self._claimed.add(url)
            self._paths[url] = rel
        if plain is not None and rel != plain:
            self._log("info", "Two addresses would share the file %s. "
                              "%s is saved as %s." % (plain, url, rel))
        self._note_manifest_claim(url, rel, is_page)
        return True

    def _open_robots(self):
        parts = urlsplit(self.start_url)
        robots_url = urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))
        headers = self._request_headers(robots_url, default_referer=False)
        data = None
        for attempt in range(4):
            if not self._wait_for_request():
                return
            try:
                request = Request(robots_url, headers=headers)
                try:
                    with tls.opener().open(request, timeout=self.opt.timeout) as response:
                        data = self._read_body(response, 2 * 1024 * 1024)
                except urlerror.HTTPError:
                    raise
                except (urlerror.URLError, OSError, http.client.HTTPException) as exc:
                    if not tls.is_cert_error(exc):
                        raise
                    self._log("warn", "The first certificate check failed for robots.txt. "
                                      "Trying the macOS certificate list.")
                    request = Request(robots_url, headers=headers)
                    with tls.opener(wide=True).open(request, timeout=self.opt.timeout) as response:
                        data = self._read_body(response, 2 * 1024 * 1024)
                break
            except urlerror.HTTPError as exc:
                code = exc.code
                reply = exc.headers or {}
                if _challenge_reason(exc):
                    _close_http_error(exc)
                    self._log("warn", "robots.txt needs a browser check. "
                                      "SiteGrab cannot read its rules.")
                    return
                if code in RETRY_HTTP_CODES and attempt < 3:
                    delay = _retry_after_seconds(reply, 1.0 * (2 ** attempt))
                    _close_http_error(exc)
                    self._pause_requests(delay + random.uniform(0.0, 0.25))
                    continue
                if code in (401, 403):
                    self._robots_blocked = True
                    if self.opt.robots:
                        self._log("warn", "robots.txt blocks this site (HTTP %d). "
                                          "Use --ignore-robots only if you have permission."
                                  % code)
                return
            except Exception:
                return
        if data is None:
            return
        text = data.decode("utf-8", "replace")
        for line in text.splitlines():
            line = line.strip()
            if not line.lower().startswith("sitemap:"):
                continue
            value = line.split(":", 1)[1].strip()
            if not value:
                continue
            found = urljoin(robots_url, value)
            if found not in self._robots_sitemaps and len(self._robots_sitemaps) < SITEMAP_MAX_FILES:
                self._robots_sitemaps.append(found)
        parser = RobotFileParser()
        parser.parse(text.splitlines())
        self._robots = parser

    def _load_robots(self):
        if self.opt.robots or (self.opt.sitemap and self.opt.depth >= 1):
            self._open_robots()

    def _iter_sitemap_urls(self):
        """Yield same-host addresses from robots.txt sitemaps and usual names."""
        if not self.opt.sitemap or self.opt.depth < 1:
            return
        parts = urlsplit(self.start_url)
        base = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
        queue = list(self._robots_sitemaps)
        for default_name in ("sitemap.xml", "sitemap-index.xml"):
            default = base + default_name
            if default not in queue:
                queue.append(default)
        seen = set()
        seen_pages = set()
        scanned = 0
        failures = 0
        while (queue and len(seen) < SITEMAP_MAX_FILES
               and not self._stop_event.is_set()):
            url = queue.pop(0)
            if url in seen:
                continue
            seen.add(url)
            text = self._sitemap_text(url)
            if text is None:
                failures += 1
                if failures >= 3:
                    break
                continue
            kind, locs = sitemaps.entries(text)
            if kind == "index":
                for value in locs:
                    child = urljoin(url, value.strip())
                    if child not in seen and child not in queue:
                        queue.append(child)
                continue
            if kind != "urlset":
                continue
            for value in locs:
                if self._stop_event.is_set():
                    break
                scanned += 1
                if scanned > SITEMAP_MAX_URLS:
                    break
                try:
                    target = clean_url(urljoin(url, value.strip()))
                except ValueError:
                    continue
                if not is_same_host(target, self.start_url):
                    continue
                if target in seen_pages:
                    continue
                seen_pages.add(target)
                yield target
            if scanned > SITEMAP_MAX_URLS:
                break

    def _sitemap_pages(self):
        """Page addresses from robots.txt sitemaps and the usual sitemap names.

        A sitemap names pages that no link names. These pages join the
        first round, so their own links are followed too. Only depth 1 and
        up uses sitemaps, because depth 0 means one page.
        """
        if not self.opt.sitemap or self.opt.depth < 1:
            return []
        pages = []
        for target in self._iter_sitemap_urls():
            if self._stop_event.is_set():
                break
            if self._is_claimed(target):
                continue
            if not self._allowed(target, True):
                continue
            if not self._robots_ok(target):
                continue
            with self._lock:
                if self.pages_claimed >= self.opt.max_pages:
                    break
            if not self._claim(target, True):
                break
            pages.append(target)
        if pages:
            self._log("info", "Sitemap added %d page%s."
                      % (len(pages), "" if len(pages) == 1 else "s"))
        return pages

    def _sitemap_text(self, url):
        fetched = self._fetch(url, quiet=True, limit=SITEMAP_MAX_BYTES,
                              retries=4, timeout=min(self.opt.timeout, 10.0))
        if fetched is None or fetched is _PERMANENT or fetched is _CHALLENGE:
            return None
        data = fetched.data
        if data[:2] == b"\x1f\x8b":
            try:
                data = compression.decode(data, "gzip", SITEMAP_MAX_BYTES)
            except compression.CompressionError:
                return None
        text = decode_text(data, fetched.charset)
        return text if text.strip() else None

    # ---- page picking ------------------------------------------------

    def _discover_sitemap_urls(self):
        """Same-host page addresses from sitemaps, without claiming pages."""
        pages = []
        for target in self._iter_sitemap_urls():
            if self._stop_event.is_set():
                break
            if not is_safe_page_url(target):
                continue
            if not self._allowed(target, True):
                continue
            if not self._robots_ok(target):
                continue
            pages.append(target)
        return pages

    def discover_pages(self):
        """Find pages from links and sitemaps without saving any files.

        The start page and linked HTML pages are read up to the depth
        limit. Sitemaps are read too. Chrome is not used. The result is a
        list for the page picker, grouped by section on the page.
        """
        pages = []
        seen = set()
        limited_pages = False
        start_clean = clean_url(self.start_url)
        if self._stop_event.is_set():
            return {"url": self.start_url, "pages": [], "total": 0,
                    "limited": False, "note": "", "stopped": True}
        self._load_robots()

        def add_page(url):
            nonlocal limited_pages
            target = clean_url(url)
            if target in seen:
                return False
            if len(pages) >= DISCOVER_MAX_PAGES:
                limited_pages = True
                return False
            seen.add(target)
            pages.append(target)
            return True

        if self._robots_ok(self.start_url):
            add_page(self.start_url)
        sitemap_pages = []
        if (self.opt.sitemap and self.opt.depth >= 1
                and not self._stop_event.is_set()):
            try:
                sitemap_pages = self._discover_sitemap_urls()
            except Exception as exc:
                self._log("warn", "Could not read the sitemap: %s" % exc)
                sitemap_pages = []
            for url in sitemap_pages:
                if self._stop_event.is_set():
                    break
                add_page(url)
        self._emit({"type": "progress", "pages": len(pages), "files": 0,
                    "bytes": 0, "errors": 0, "url": ""})
        queue = []
        queued = set()
        if self.opt.depth >= 1 and not self._stop_event.is_set():
            seeds = []
            if start_clean in seen:
                seeds.append(start_clean)
            for url in sitemap_pages:
                if url in seen and url not in seeds:
                    seeds.append(url)
            for url in seeds:
                if url not in queued:
                    queued.add(url)
                    queue.append((url, 0))
        fetch_budget = max(1, min(int(self.opt.max_pages or 1), DISCOVER_MAX_FETCH))
        fetched_count = 0
        fetch_limited = False
        while queue and not self._stop_event.is_set():
            if fetched_count >= fetch_budget:
                fetch_limited = True
                break
            url, depth = queue.pop(0)
            fetched_count += 1
            fetched = self._fetch(url, quiet=True, retries=2)
            if (fetched is None or fetched is _PERMANENT
                    or fetched is _CHALLENGE or fetched.not_modified):
                continue
            if not _is_html(fetched.mime):
                continue
            text = decode_text(fetched.data, fetched.charset)
            scan = rewrite.scan_html(text)
            base_url = fetched.final_url or url
            if scan.base_value:
                candidate = htmlmod.unescape(scan.base_value).strip()
                if candidate:
                    base_url = urljoin(base_url, candidate)
            added = False
            for ref in scan.refs:
                if ref.kind != rewrite.PAGE:
                    continue
                value = htmlmod.unescape(ref.value) if ref.escaped else ref.value
                resolved = _link_target(value, base_url)
                if resolved is None:
                    continue
                target, _absolute = resolved
                if not is_same_host(target, self.start_url):
                    continue
                if not is_safe_page_url(target):
                    continue
                child_depth = depth + 1
                if child_depth > self.opt.depth:
                    continue
                if not self._allowed(target, True):
                    continue
                if not self._robots_ok(target):
                    continue
                if add_page(target):
                    added = True
                if (target not in queued and child_depth < self.opt.depth
                        and not self._stop_event.is_set()):
                    queued.add(target)
                    queue.append((target, child_depth))
            if added:
                self._emit({"type": "progress", "pages": len(pages), "files": 0,
                            "bytes": 0, "errors": 0, "url": ""})
        notes = []
        if self._stop_event.is_set():
            notes.append("Stopped before the list was complete.")
        if fetch_limited:
            notes.append("Checked %d pages for links; more pages may exist."
                         % fetch_budget)
        if limited_pages:
            notes.append("The list stops at %d pages." % DISCOVER_MAX_PAGES)
        entries = []
        for url in pages:
            parts = urlsplit(url)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            entries.append({"url": url, "path": path,
                            "section": _page_section(url)})
        entries.sort(key=lambda item: (0 if item["url"] == start_clean else 1,
                                       item["section"], item["path"], item["url"]))
        result = {"url": self.start_url, "pages": entries, "total": len(entries),
                  "limited": bool(fetch_limited or limited_pages),
                  "note": " ".join(notes), "stopped": self._stop_event.is_set()}
        if result["stopped"]:
            self._log("warn", "Stopped after finding %d page%s."
                      % (len(entries), "" if len(entries) == 1 else "s"))
        elif entries:
            self._log("info", "Found %d page%s from links and sitemaps."
                      % (len(entries), "" if len(entries) == 1 else "s"))
        else:
            self._log("warn", "No pages were found. Check the address and the log.")
        return result

    def _robots_ok(self, url):
        if not self.opt.robots:
            return True
        if self._robots_blocked:
            return False
        if self._robots is None:
            return True
        try:
            return self._robots.can_fetch("SiteGrab", url)
        except Exception:
            return True

    def _note_robots_block(self, url):
        with self._lock:
            if url in self._robots_seen:
                return
            self._robots_seen.add(url)
            self.robots_skipped += 1
            self._record_skipped(url, "blocked by robots.txt")
            count = self.robots_skipped
        if count <= 3:
            self._log("warn", "robots.txt says no: %s" % url)

    # ---- fetching ----------------------------------------------------

    def _opener(self, wide=False):
        key = "opener_wide" if wide else "opener"
        opener = getattr(self._thread_local, key, None)
        if opener is None:
            opener = tls.opener(wide=wide)
            setattr(self._thread_local, key, opener)
        return opener

    def _note_referer(self, target, parent):
        """Remember the page or file that named a target."""
        if not target or not parent:
            return
        try:
            key = clean_url(target)
        except ValueError:
            return
        with self._lock:
            self._referers.setdefault(key, parent)

    def _referer_parent(self, base_url):
        """The page that named this file, or the file itself for inline code."""
        try:
            key = clean_url(base_url)
        except ValueError:
            return base_url
        with self._lock:
            return self._referers.get(key) or base_url

    def _request_headers(self, url, default_referer=True):
        """Headers that a normal desktop browser sends."""
        headers = {
            "User-Agent": self.opt.user_agent,
            "Accept": _accept_for(url),
            "Accept-Language": DEFAULT_ACCEPT_LANGUAGE,
            "Accept-Encoding": compression.ACCEPT_ENCODING,
            "Upgrade-Insecure-Requests": "1",
        }
        with self._lock:
            referer = self._referers.get(url, "")
        if not referer and default_referer and url != self.start_url:
            referer = self.start_url
        if referer:
            if _same_origin(url, referer):
                value = referer
            else:
                parts = urlsplit(referer)
                value = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
            headers["Referer"] = quote(value, safe=":/?#[]@!$&'()*+,;=%")
        return headers

    def _prefetch_start(self):
        """Fetch the start page once, so a blocked start stops the crawl."""
        if self.opt.render_js:
            return
        fetched = self._fetch(self.start_url, conditional=True)
        if fetched is _CHALLENGE:
            self._start_blocked = True
            self._mark_failed(self.start_url, self._target_rel(self.start_url))
            self._log("warn", "The start page needs a browser check. SiteGrab "
                              "stopped because it cannot save this page with a "
                              "normal request.")
            return
        self._prefetched[self.start_url] = fetched

    def _wait_for_request(self):
        """Space request starts for all workers, not one sleep per thread."""
        while not self._stop_event.is_set():
            with self._request_lock:
                wait = self._next_request_at - time.monotonic()
                if wait <= 0:
                    self._next_request_at = (time.monotonic()
                                             + max(0.0, self.opt.delay))
                    return True
            time.sleep(min(wait, 0.25))
        return False

    def _pause_requests(self, seconds):
        with self._request_lock:
            until = time.monotonic() + max(0.0, seconds)
            if until > self._next_request_at:
                self._next_request_at = until

    def _note_challenge(self, url):
        with self._lock:
            self.skipped += 1
            self._record_skipped(url, "blocked by a browser check")
            count = self.skipped
        if count <= 3:
            self._log("warn", "%s — the site needs a browser check; skipped." % url)

    def _note_rate_limit_error(self):
        with self._lock:
            self._rate_limit_errors += 1
            count = self._rate_limit_errors
        if count == RATE_LIMIT_STOP:
            self._log("warn", "The server is still limiting requests after %d files. "
                              "Stopping this run. Try again later with fewer threads "
                              "and a pause." % count)
            self._stop_event.set()

    def _fetch(self, url, quiet=False, limit=None, retries=4, timeout=None,
               conditional=False):
        if self._stop_event.is_set():
            return None
        wait = self.opt.timeout if timeout is None else timeout
        attempts = max(1, retries)
        if not self._robots_ok(url):
            self._note_robots_block(url)
            return None
        headers = self._request_headers(url)
        if conditional and not self.opt.overwrite:
            entry = self._manifest_entry(url)
            if entry and entry.get("status") == "complete":
                rel = self._target_rel(url)
                if os.path.isfile(self._abs_path(rel)):
                    if entry.get("etag"):
                        headers["If-None-Match"] = entry["etag"]
                    if entry.get("last_modified"):
                        headers["If-Modified-Since"] = entry["last_modified"]
        wide = self._wide_trust
        last_error = None
        for attempt in range(attempts):
            if self._stop_event.is_set():
                return None
            if not self._wait_for_request():
                return None
            try:
                request = Request(url, headers=headers)
                with self._opener(wide).open(request, timeout=wait) as response:
                    data = self._read_body(response, limit)
                    mime, charset = _mime_of(response.headers, response.geturl())
                    etag = response.headers.get("ETag") or ""
                    last_modified = response.headers.get("Last-Modified") or ""
                    return Fetched(data, response.geturl(), mime, charset,
                                   etag=etag, last_modified=last_modified)
            except urlerror.HTTPError as exc:
                code = exc.code
                reason = exc.reason or ""
                reply = exc.headers or {}
                if code == 304 and conditional:
                    result = Fetched(b"", url, "", "",
                                     etag=reply.get("ETag") or "",
                                     last_modified=reply.get("Last-Modified") or "",
                                     not_modified=True)
                    _close_http_error(exc)
                    return result
                if _challenge_reason(exc):
                    _close_http_error(exc)
                    if not quiet:
                        self._note_challenge(url)
                    return _CHALLENGE
                if code in RETRY_HTTP_CODES and attempt < attempts - 1:
                    delay = _retry_after_seconds(reply, 1.0 * (2 ** attempt))
                    _close_http_error(exc)
                    self._pause_requests(delay + random.uniform(0.0, 0.25))
                    if not quiet:
                        with self._lock:
                            first = not self._rate_limit_notice
                            self._rate_limit_notice = True
                        if first:
                            self._log("warn", "The server is limiting requests. "
                                              "Waiting before a retry.")
                    continue
                _close_http_error(exc)
                if not quiet:
                    detail = "%d %s" % (code, reason)
                    if code in RETRY_HTTP_CODES:
                        detail += " after %d tries" % attempts
                    self._record_error(url, "HTTP " + detail)
                    if code == 429:
                        self._note_rate_limit_error()
                    if _permanent_http(code):
                        return _PERMANENT
                return None
            except FetchError as exc:
                if self._stop_event.is_set():
                    return None
                if not quiet:
                    self._record_error(url, str(exc))
                    return _PERMANENT
                return None
            except (urlerror.URLError, OSError, TimeoutError, ValueError,
                    http.client.HTTPException) as exc:
                last_error = exc
                if not wide and tls.is_cert_error(exc) and not self._stop_event.is_set():
                    wide = True
                    self._wide_trust = True
                    self._log("info", "The first certificate check failed. "
                                      "Trying the macOS certificate list.")
                    continue
                if attempt < attempts - 1 and not self._stop_event.is_set():
                    time.sleep(0.4)
                    continue
                break
            except Exception as exc:
                last_error = exc
                break
        if self._stop_event.is_set():
            return None
        if quiet:
            return None
        if tls.is_cert_error(last_error):
            self._record_error(url, "certificate check failed. This Mac does not "
                                    "trust this site. Check the date and time, or "
                                    "update macOS.")
        else:
            self._record_error(url, "network error: %s" % (last_error or "unknown"))
        return None

    def _read_body(self, response, limit=None):
        if limit is None:
            limit = self.opt.max_file_mb * 1024 * 1024 if self.opt.max_file_mb else 0
        chunks = []
        total = 0
        while True:
            if self._stop_event.is_set():
                raise FetchError("stopped")
            chunk = response.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if limit and total > limit:
                raise FetchError("file is larger than %d MB" % self.opt.max_file_mb)
            chunks.append(chunk)
        data = b"".join(chunks)
        header = (response.headers.get("Content-Encoding") or "").strip().lower()
        if data and header:
            types = [part.split(";", 1)[0].strip()
                     for part in header.split(",") if part.strip()]
            try:
                for encoding in reversed(types):
                    data = compression.decode(data, encoding, limit)
            except compression.CompressionError as exc:
                raise FetchError(str(exc)) from exc
        if limit and len(data) > limit:
            raise FetchError("file is larger than %d MB after unpacking"
                             % self.opt.max_file_mb)
        return data

    # ---- saving ------------------------------------------------------

    def _write(self, rel, data):
        path = self._abs_path(rel)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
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

    def _mark_saved(self, url, rel, size, is_page):
        with self._lock:
            self.files_saved += 1
            self.bytes_saved += size
            if is_page:
                self.pages_saved += 1
        self._log("file", rel)
        self._emit_saved_progress(url)

    def _emit_saved_progress(self, url):
        with self._lock:
            event = {
                "type": "progress",
                "pages": self.pages_saved,
                "files": self.files_saved,
                "bytes": self.bytes_saved,
                "errors": self.errors,
                "url": url,
            }
        self._emit(event)

    def _save_text(self, url, rel, text, is_page):
        data = text.encode("utf-8", "replace")
        try:
            self._write(rel, data)
        except OSError as exc:
            self._record_error(url, "cannot write file: %s" % exc)
            return False
        self._mark_saved(url, rel, len(data), is_page)
        if is_page:
            try:
                self._search.update(rel, url, text)
            except Exception as exc:
                if not self._search_warned:
                    self._search_warned = True
                    self._log("warn", "Could not update the search word list: %s" % exc)
        return True

    def _save_bytes(self, url, rel, data, is_page=False):
        try:
            self._write(rel, data)
        except OSError as exc:
            self._record_error(url, "cannot write file: %s" % exc)
            return False
        self._mark_saved(url, rel, len(data), is_page)
        return True

    # ---- page jobs ---------------------------------------------------

    def _page_round(self, urls, depth):
        children = []
        assets = []
        workers = 1 if self.opt.render_js else max(1, min(self.opt.threads, len(urls)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(self._page_job, url, depth) for url in urls]
            for future in as_completed(futures):
                try:
                    found_children, found_assets = future.result()
                except Exception as exc:
                    self._record_error("page", "worker error: %s" % exc)
                    continue
                children.extend(found_children)
                assets.extend(found_assets)
        return children, assets

    def _page_job(self, url, depth):
        if self._stop_event.is_set():
            return [], []
        rel = self._target_rel(url)
        seed_depth = self._seed_depths.get(url, depth)
        if self.opt.render_js and not paths.looks_binary(url):
            return self._render_job(url, rel, seed_depth)
        with self._lock:
            fetched = self._prefetched.pop(url, _MISSING)
        if fetched is _MISSING:
            fetched = self._fetch(url, conditional=True)
        if fetched is _CHALLENGE:
            self._mark_failed(url, rel)
            return [], []
        if fetched is _PERMANENT:
            self._mark_failed(url, rel)
            return [], []
        if fetched is None:
            return [], []
        if fetched.not_modified:
            self._mark_not_modified(url, rel, fetched)
            self._record_unchanged(url, rel)
            return [], []

        if not _is_html(fetched.mime):
            if self._save_bytes(url, rel, fetched.data):
                self._mark_complete(url, rel, fetched, False)
            return [], []

        self._note_page_base(url, fetched.final_url)
        text = decode_text(fetched.data, fetched.charset)
        scan = rewrite.scan_html(text)
        base_url = fetched.final_url
        if scan.base_value:
            candidate = htmlmod.unescape(scan.base_value).strip()
            if candidate:
                base_url = urljoin(fetched.final_url, candidate)
        self._note_manifest_hints(base_url, text, scan)

        children = []
        assets = []

        def resolve(value, kind):
            if kind == rewrite.BASE:
                return "."
            return self._resolve_ref(value, base_url, rel, kind, seed_depth,
                                     children, assets, fetched.final_url)

        new_text = rewrite.rewrite_text(text, scan.refs, resolve)
        new_text = rewrite.rewrite_script_urls(new_text, self._local_script_url)
        new_text = rewrite.ensure_html_charset(new_text)
        new_text = self._interactive_rewrite(text, new_text, base_url, rel, url)
        if self._save_text(url, rel, new_text, is_page=True):
            self._mark_complete(url, rel, fetched, True, seed_depth)
        self._note_child_depths(children, seed_depth + 1)
        self._collect_inline_scripts(text, base_url, rel, assets)
        return children, assets

    def _note_child_depths(self, children, depth):
        with self._lock:
            for url in children:
                current = self._seed_depths.get(url)
                if current is None or depth < current:
                    self._seed_depths[url] = depth

    def _render_job(self, url, rel, depth):
        """Save a page as the browser sees it, and the files it loaded."""
        if not self._robots_ok(url):
            self._note_robots_block(url)
            return [], []
        try:
            page = self.renderer.render(url, self._stop_event.is_set)
        except render.NavigateError as exc:
            self._record_error(url, str(exc))
            return [], []
        except render.RenderError as exc:
            page = self._render_again(url, exc)
            if page is None:
                return [], []
        children, assets = self._save_rendered_page(url, rel, page, depth)
        if not self._readonly:
            self._capture_hash_routes(page.html or "", page.final_url or url,
                                      depth, children, assets)
        return children, assets

    def _note_page_base(self, url, final_url):
        """Keep the address that resolved the links inside a saved page."""
        with self._lock:
            self._page_bases[url] = clean_url(final_url or url)

    def _save_rendered_page(self, url, rel, page, depth, static=False):
        """Save one rendered DOM, and return the pages and files it names."""
        self._note_page_base(url, page.final_url or url)
        text = page.html or ""
        if self._readonly:
            text = rewrite.make_readonly_html(
                text, page.final_url or url, time.strftime("%Y-%m-%d %H:%M"))
        elif static:
            # A hash route page is a finished picture of one state. Its app
            # script would reset it to the start route on file://, so remove
            # scripts and keep the rendered text, links and pictures.
            text = rewrite.strip_scripts(text)
        base_url = page.final_url or url
        scan = rewrite.scan_html(text)
        if scan.base_value:
            candidate = htmlmod.unescape(scan.base_value).strip()
            if candidate:
                base_url = urljoin(base_url, candidate)
        if not self._readonly:
            self._note_manifest_hints(base_url, text, scan)
        children = []
        assets = []

        def resolve(value, kind):
            if kind == rewrite.BASE:
                return "."
            return self._resolve_ref(value, base_url, rel, kind, depth, children, assets,
                                     page.final_url or url)

        new_text = rewrite.rewrite_text(text, scan.refs, resolve)
        if not self._readonly:
            new_text = rewrite.rewrite_script_urls(new_text, self._local_script_url)
        new_text = rewrite.ensure_html_charset(new_text)
        if not self._readonly:
            new_text = self._interactive_rewrite(text, new_text, base_url, rel,
                                                 page.final_url or url)
        if self._save_text(url, rel, new_text, is_page=True):
            self._mark_complete(url, rel, None, True, depth)
        if not self._readonly:
            self._note_child_depths(children, depth + 1)
            self._collect_inline_scripts(text, base_url, rel, assets)
        self._save_render_resources(url, page.resources)
        return children, assets

    def _interactive_rewrite(self, source_text, new_text, base_url, rel,
                             source_url=""):
        """Save exercise tests and point their form at the local runner."""
        if not self.opt.interactive:
            return new_text
        try:
            data = interactive.extract_page(source_text, source_url or base_url, rel)
            if not data:
                return new_text
            if source_url:
                data["source_url"] = source_url
            interactive.write_sidecar(self.site_dir, rel, data)
            endpoint = str(data.get("endpoint") or "")
            if endpoint:
                with self._lock:
                    self._exercise_endpoints.add(endpoint)
            return rewrite.rewrite_interactive(
                new_text, base_url, rel, endpoint, data.get("form_name") or "")
        except (OSError, ValueError) as exc:
            self._log("warn", "Could not save the exercise tests for %s: %s"
                      % (rel, exc))
            return new_text

    def _capture_hash_routes(self, text, page_url, depth, children, assets):
        """Render each hash link in a page, and save its own static HTML."""
        if self.renderer is None:
            return
        queue = self._hash_links(text, page_url)
        seen = set()
        while queue and not self._stop_event.is_set():
            base_url, fragment = queue.pop(0)
            key = (base_url, fragment)
            if key in seen:
                continue
            seen.add(key)
            if not self._allowed(base_url, True):
                continue
            if not self._robots_ok(base_url):
                self._note_robots_block(base_url)
                continue
            claim = self._claim_hash_route(base_url, fragment)
            if claim is None:
                continue
            route_url, rel = claim
            try:
                page = self.renderer.render(base_url, self._stop_event.is_set,
                                            hash_route=fragment)
            except render.NavigateError as exc:
                self._record_error(route_url, str(exc))
                self._mark_failed(route_url, rel)
                continue
            except render.RenderError as exc:
                page = self._render_again(base_url, exc, fragment)
                if page is None:
                    self._mark_failed(route_url, rel)
                    continue
            route_children, route_assets = self._save_rendered_page(
                route_url, rel, page, depth, static=True)
            children.extend(route_children)
            assets.extend(route_assets)
            for item in self._hash_links(page.html or "", page.final_url or base_url):
                if item not in seen:
                    queue.append(item)

    def _hash_links(self, text, base_url):
        """The hash routes in a rendered page, as (page base, '#/route')."""
        found = []
        seen = set()
        for ref in rewrite.scan_html(text).refs:
            if ref.kind != rewrite.PAGE:
                continue
            value = htmlmod.unescape(ref.value) if ref.escaped else ref.value
            value = (value or "").strip()
            if not value or len(value) > 2000:
                continue
            item = self._hash_route_from(value, base_url)
            if item is not None and item not in seen:
                seen.add(item)
                found.append(item)
        return found

    def _hash_plain_rel(self, base_url, fragment):
        """The clean local HTML path for one hash route."""
        route = (fragment or "").lstrip("#")
        if route.startswith("!"):
            route = route[1:]
        route = route.lstrip("/")
        route_url = urlunsplit(("http", "route.invalid", "/" + route, "", ""))
        rel = paths.url_to_relpath(route_url)
        base_rel = self._target_rel(clean_url(base_url))
        base_dir = posixpath.dirname(base_rel)
        if base_dir:
            rel = posixpath.join(base_dir, rel)
        ext = posixpath.splitext(rel)[1].lower()
        if ext not in (".html", ".htm", ".xhtml"):
            rel += ".html"
        return rel

    def _pick_hash_rel(self, route_url, plain):
        """Pick a route file name. Hold the lock."""
        key = paths.case_key(plain)
        owner = self._path_keys.get(key)
        if owner is None or owner == route_url:
            self._path_keys[key] = route_url
            return plain
        digest = hashlib.sha256(route_url.encode("utf-8")).hexdigest()
        for length in (8, 12, 16, 32, 64):
            candidate = paths.with_hash(plain, digest[:length])
            candidate_key = paths.case_key(candidate)
            if candidate_key not in self._path_keys:
                self._path_keys[candidate_key] = route_url
                return candidate
        count = 2
        while True:
            candidate = paths.with_hash(plain, "%s-%d" % (digest, count))
            candidate_key = paths.case_key(candidate)
            if candidate_key not in self._path_keys:
                self._path_keys[candidate_key] = route_url
                return candidate
            count += 1

    def _note_page_limit(self):
        if self._limit_pages:
            return
        self._limit_pages = True
        self._log("warn", "Page limit reached (%d). Increase it with --pages."
                  % self.opt.max_pages)

    def _claim_hash_route(self, base_url, fragment):
        """Claim one route page, or return None when it is not saved."""
        base = clean_url(base_url)
        route_url = base + fragment
        with self._lock:
            if route_url in self._claimed:
                return None
            rel = self._paths.get(route_url)
            home = fragment in ("#/", "#!/")
            if rel is not None:
                base_rel = self._paths.get(base)
                if home and base_rel is not None and rel == base_rel:
                    return None  # the home route is the page itself
                if self.pages_claimed >= self.opt.max_pages:
                    self.limit_pages_skipped += 1
                    self._record_skipped(route_url, "past the page limit")
                    self._note_page_limit()
                    return None
                if base_rel is not None and rel == base_rel:
                    # An older name must not make a route overwrite its page.
                    rel = self._pick_hash_rel(route_url, self._hash_plain_rel(base,
                                                                             fragment))
                    self._paths[route_url] = rel
                self.pages_claimed += 1
                self._claimed.add(route_url)
            else:
                base_rel = self._paths.get(base)
                plain = self._hash_plain_rel(base, fragment)
                if home and base_rel is not None and plain == base_rel:
                    self._paths[route_url] = base_rel
                    return None  # '#/' on the start page is that page
                if self.pages_claimed >= self.opt.max_pages:
                    self.limit_pages_skipped += 1
                    self._record_skipped(route_url, "past the page limit")
                    self._note_page_limit()
                    return None
                rel = self._pick_hash_rel(route_url, plain)
                self.pages_claimed += 1
                self._claimed.add(route_url)
                self._paths[route_url] = rel
        self._note_manifest_claim(route_url, rel, True)
        return route_url, rel

    def _render_again(self, url, first_error, hash_route=""):
        """Start a new Chrome after a crash or a lost connection, then retry."""
        if self._stop_event.is_set():
            self._record_error(url, str(first_error))
            return None
        self._log("warn", "Chrome had a problem (%s). Starting it again." % first_error)
        self._stop_renderer()
        try:
            self._start_renderer()
            return self.renderer.render(url, self._stop_event.is_set,
                                        hash_route=hash_route)
        except (render.RenderError, RuntimeError) as exc:
            self._record_error(url, "%s (a second try failed: %s)" % (first_error, exc))
            return None

    def _save_render_resources(self, page_url, resources):
        """Save the files that the browser loaded for the page.

        These are real responses, so a path that a script builds is found
        without guessing it from text. Pages (HTML) are not saved here:
        each one is rendered and saved on its own.
        """
        page_key = clean_url(page_url)
        for item in resources:
            raw = (item.get("url") or "").strip()
            if not raw or raw.startswith(("data:", "blob:", "about:")):
                continue
            try:
                target = clean_url(raw)
            except ValueError:
                continue
            if target == page_key:
                continue
            if not is_same_host(target, self.start_url) and not self.opt.external:
                continue
            mime = (item.get("mime") or "").split(";")[0].strip().lower()
            if mime in ("text/html", "application/xhtml+xml"):
                continue
            if self._readonly and (
                    _is_js(mime)
                    or posixpath.splitext(urlsplit(target).path)[1].lower()
                    in (".js", ".mjs", ".cjs")):
                continue
            if not self._render_file_wanted(target, mime):
                continue
            data = item.get("data") or b""
            if not data:
                continue
            with self._lock:
                if target in self._render_saved:
                    continue
                self._render_saved.add(target)
            if not self._is_claimed(target):
                if not self._claim(target, False):
                    continue
            rel = self._target_rel(target)
            if os.path.exists(self._abs_path(rel)) and not self.opt.overwrite:
                continue
            if mime.startswith("text/") or mime in (
                    "application/javascript", "application/json",
                    "application/x-javascript", "application/xml"):
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    text = None
            else:
                text = None
            script = _is_js(mime)
            if self.opt.interactive and not script:
                ext = posixpath.splitext(urlsplit(target).path)[1].lower()
                script = ext in (".js", ".mjs", ".cjs")
            if text is not None and _is_css(mime):
                self._save_css_text(target, rel, text, target)
            elif text is not None and script:
                self._save_js_text(target, rel, text, target)
            elif self._save_bytes(target, rel, data):
                self._mark_complete(target, rel, None, False)

    def _render_file_wanted(self, url, mime):
        ext = posixpath.splitext(urlsplit(url).path)[1].lower()
        if ext in rewrite.JS_ASSET_EXTS:
            return True
        if mime.startswith(("image/", "font/", "audio/", "video/", "model/")):
            return True
        return mime in (
            "text/css", "application/json", "application/wasm", "application/xml",
            "text/xml", "application/javascript", "text/javascript",
            "application/x-javascript", "text/plain", "application/ld+json",
        )

    def _resolve_ref(self, value, base_url, from_rel, kind, depth, children, assets,
                     referer_url=""):
        resolved = _link_target(value, base_url)
        if resolved is None:
            return None
        target, absolute = resolved
        parts = urlsplit(absolute)
        self._note_referer(target, referer_url or base_url)
        same = is_same_host(target, self.start_url)
        effective = rewrite.ASSET if kind == rewrite.CSS_CUSTOM else kind
        if effective == rewrite.PAGE:
            if not same:
                return absolute
            if self._unsafe_page(target):
                return absolute
            if paths.looks_binary(target):
                effective = rewrite.ASSET
            elif depth + 1 > self.opt.depth:
                return absolute
        elif not same and not self.opt.external:
            return absolute
        if not self._allowed(target, effective == rewrite.PAGE):
            return absolute
        if not self._robots_ok(target):
            self._note_robots_block(target)
            return absolute
        known = self._is_claimed(target)
        if not known and not self._claim(target, effective == rewrite.PAGE):
            return absolute
        target_rel = self._target_rel(target)
        if not known:
            if effective == rewrite.PAGE:
                children.append(target)
            else:
                assets.append(target)
        if kind == rewrite.CSS_CUSTOM:
            return "/" + target_rel
        return paths.href_to(from_rel, target_rel, parts.fragment)

    # ---- scripts -----------------------------------------------------

    def _collect_inline_scripts(self, text, base_url, from_rel, discovered):
        import_map, blocks = rewrite.scan_scripts(text)
        for target in import_map.values():
            if target.endswith("/"):
                continue
            ext = posixpath.splitext(urlsplit(target).path)[1].lower()
            if ext in (".js", ".mjs", ".cjs"):
                self._claim_script_asset(target, base_url, from_rel, discovered)
        for is_module, body in blocks:
            scan = rewrite.scan_js(body)
            self._scan_javascript(body, base_url, from_rel, discovered,
                                  import_map if is_module else None,
                                  scan=scan)

    def _scan_javascript(self, text, base_url, from_rel, discovered, import_map=None,
                         scan=None, manifest=False):
        if scan is None:
            scan = rewrite.scan_js(text)
        if not manifest:
            self._note_script_bases(scan["dirs"])
        for spec in scan["imports"]:
            target = None
            if spec.startswith(("./", "../", "/", "//", "http://", "https://")):
                target = spec
            else:
                if import_map is not None:
                    target = rewrite.resolve_import(spec, import_map)
                if target is None:
                    ext = posixpath.splitext(urlsplit(spec).path)[1].lower()
                    if ext in (".js", ".mjs", ".cjs", ".css", ".json",
                               ".wasm", ".map"):
                        target = spec
            if not target:
                continue
            self._claim_script_asset(target, base_url, from_rel, discovered)
        bases = [] if manifest else self._base_urls()
        draco_dirs = [] if manifest else [
            item for item in scan["dirs"]
            if "draco" in item.lower() and _plain_relative(item)
        ]
        base_draco = bool(bases and draco_dirs)
        page_referer = (base_url if from_rel.lower().endswith((".html", ".htm", ".xhtml"))
                        else self._referer_parent(base_url))
        for value in scan["pages"]:
            self._note_script_page(value, base_url, page_referer)
        if manifest:
            return
        for value in scan["assets"]:
            if base_draco and "/libs/draco/" in value:
                continue
            self._claim_script_asset(value, base_url, from_rel, discovered)
            if bases and "/" in value and _plain_relative(value):
                for base in bases:
                    self._claim_script_asset(base + value, base_url, from_rel, discovered)
        for directory in draco_dirs:
            names = ("draco_decoder.wasm", "draco_wasm_wrapper.js")
            if bases:
                for base in bases:
                    for name in names:
                        self._claim_script_asset(base + directory + name, base_url,
                                                 from_rel, discovered)
            else:
                for name in names:
                    self._claim_script_asset(directory + name, base_url, from_rel,
                                             discovered)

    def _base_urls(self):
        with self._lock:
            return list(self._script_bases)

    def _note_script_bases(self, values):
        found = []
        for raw in values:
            url = (raw or "").strip()
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or parts.query:
                continue
            if not parts.path.endswith("/") or not is_same_host(url, self.start_url):
                continue
            last = posixpath.basename(parts.path.rstrip("/").lower())
            if last in SCRIPT_BASE_DIRS:
                found.append(clean_url(url).rstrip("/") + "/")
        if not found:
            return
        with self._lock:
            for url in found:
                if url not in self._script_bases and len(self._script_bases) < 8:
                    self._script_bases.append(url)

    def _local_script_url(self, value):
        try:
            target = clean_url(value)
        except ValueError:
            return None
        parts = urlsplit(target)
        if parts.scheme not in ("http", "https") or not is_same_host(target, self.start_url):
            return None
        path = parts.path
        if path.endswith("/"):
            last = posixpath.basename(path.rstrip("/").lower())
            if last not in SCRIPT_BASE_DIRS:
                return None
            rel = path.strip("/")
            return "/" + rel + "/" if rel else "/"
        if not self._is_claimed(target):
            return None
        rel = self._target_rel(target)
        if not os.path.exists(self._abs_path(rel)):
            return None
        if rel.lower().endswith((".html", ".htm", ".xhtml")):
            return None  # a page: the last link pass knows the document
        return "/" + rel

    def _claim_script_asset(self, value, base_url, from_rel, discovered):
        item = (value or "").strip()
        if not item:
            return None
        name = posixpath.basename(item).lower()
        if name == "draco_decoder_gltf.wasm":
            return None
        if "/" not in item and name in ("draco_decoder.wasm", "draco_decoder.js"):
            return None
        low = item.lower()
        if low.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:", "#")):
            return None
        try:
            absolute = urljoin(base_url, item)
        except ValueError:
            return None
        parts = urlsplit(absolute)
        if parts.scheme not in ("http", "https"):
            return None
        target = clean_url(absolute)
        if from_rel.lower().endswith((".html", ".htm", ".xhtml")):
            parent = base_url
        else:
            parent = self._referer_parent(base_url)
        self._note_referer(target, parent)
        same = is_same_host(target, self.start_url)
        if buildmap.is_manifest_url(target):
            self._note_manifest_url(target)
        if not same and not self.opt.external:
            return None
        if not self._robots_ok(target):
            self._note_robots_block(target)
            return None
        if not self._is_claimed(target):
            if not self._claim(target, False):
                return None
            discovered.append(target)
        target_rel = self._target_rel(target)
        return paths.href_to(from_rel, target_rel)

    # ---- build manifests ---------------------------------------------

    def _note_manifest_url(self, url):
        """Remember a manifest file that a page or a script names."""
        if not is_same_host(url, self.start_url):
            return
        with self._lock:
            if len(self._manifest_urls) < MANIFEST_MAX_FILES * 4:
                self._manifest_urls.add(url)

    def _note_manifest_hints(self, base_url, text, scan):
        """Find manifest files in the HTML assets and the Next.js data."""
        values = []
        for ref in getattr(scan, "refs", ()):
            if ref.kind != rewrite.ASSET:
                continue
            values.append(htmlmod.unescape(ref.value) if ref.escaped else ref.value)
        for url in buildmap.manifest_hints(base_url, text, values):
            self._note_manifest_url(url)

    def _manifest_text(self, url):
        """The text of a manifest: a saved copy first, then a quiet request."""
        if self._is_claimed(url):
            rel = self._target_rel(url)
            try:
                if not os.path.isfile(self._abs_path(rel)):
                    return None
                with open(self._abs_path(rel), "rb") as handle:
                    data = handle.read(MANIFEST_MAX_BYTES + 1)
            except OSError:
                return None
            if len(data) > MANIFEST_MAX_BYTES:
                return None
            return decode_text(data)
        fetched = self._fetch(url, quiet=True, limit=MANIFEST_MAX_BYTES,
                              retries=4, timeout=min(self.opt.timeout, 10.0))
        if fetched is None or fetched is _PERMANENT or fetched is _CHALLENGE:
            return None
        return decode_text(fetched.data, fetched.charset)

    def _manifest_pass(self, probe=True):
        """Read route lists from build manifests and add the pages.

        The routes join the same script-page queue, so they obey the page
        limit, the filters, robots.txt and the safety checks. A missing or
        broken manifest is quiet: it is only a hint.
        """
        with self._lock:
            hinted = sorted(self._manifest_urls)
            self._manifest_urls = set()
        candidates = list(hinted)
        if probe:
            candidates.extend(buildmap.known_manifest_urls(self.start_url))
        seen = set()
        added = 0
        routes_seen = 0
        for url in candidates:
            if self._stop_event.is_set():
                break
            try:
                target = clean_url(url)
            except ValueError:
                continue
            if target in seen or not is_same_host(target, self.start_url):
                continue
            if len(seen) >= MANIFEST_MAX_FILES:
                break
            seen.add(target)
            if not self._robots_ok(target):
                continue
            text = self._manifest_text(target)
            if not text:
                continue
            try:
                routes = buildmap.routes_from_text(target, text)
            except Exception:  # a broken manifest is only a hint
                continue
            if not routes:
                continue
            base = buildmap.route_base(target)
            for route in routes:
                if routes_seen >= MANIFEST_MAX_ROUTES:
                    break
                routes_seen += 1
                with self._lock:
                    before = len(self._script_page_urls)
                self._note_script_page(route, base)
                with self._lock:
                    added += max(0, len(self._script_page_urls) - before)
        if added:
            self._log("info", "Build manifest found %d page%s."
                      % (added, "" if added == 1 else "s"))

    # ---- pages that only a script or manifest names -------------------

    def _note_script_page(self, value, base_url, referer=""):
        """Remember a page address that a script or manifest holds as a string."""
        item = (value or "").strip()
        if not item:
            return
        try:
            absolute = urljoin(base_url, item)
        except ValueError:
            return
        parts = urlsplit(absolute)
        if parts.scheme not in ("http", "https"):
            return
        target = clean_url(absolute)
        if not is_same_host(target, self.start_url):
            return
        path = urlsplit(target).path
        if (not posixpath.splitext(path)[1] and not path.endswith("/")
                and self._is_claimed(target + "/")):
            return  # the folder form of this page is already saved
        if referer:
            self._note_referer(target, referer)
        with self._lock:
            self._script_page_urls.add(target)

    def _reserve_script_pages(self):
        """Claim safe script or manifest pages that a stopped run did not save yet.

        The claim writes a pending entry to the manifest. The next run
        reads it, so a stop before or during the script pass does not lose
        the page. This makes no network request and follows no link.
        """
        with self._lock:
            pending = sorted(self._script_page_urls)
            self._script_page_urls = set()
        for url in pending:
            if self._is_claimed(url) or not self._allowed(url, True):
                continue
            if self._unsafe_page(url):
                continue
            if not self._robots_ok(url):
                self._note_robots_block(url)
                continue
            self._claim(url, True)

    def _script_page_pass(self):
        """Save pages that only a script or a build manifest names.

        These pages are not links, so the normal crawl never sees them.
        A script or a manifest can name one. The pass saves the page and
        its files, but does not follow links inside the page. The user's
        page limit is the only limit.
        """
        with self._lock:
            pending = sorted(self._script_page_urls)
            self._script_page_urls = set()
        saved = 0
        while pending and not self._stop_event.is_set():
            batch = []
            while pending and len(batch) < 32 and not self._stop_event.is_set():
                url = pending.pop(0)
                if self._is_claimed(url) or not self._allowed(url, True):
                    continue
                if self._unsafe_page(url):
                    continue
                if not self._robots_ok(url):
                    self._note_robots_block(url)
                    continue
                if not self._claim(url, True):
                    pending = []
                    break  # the page limit already reported this
                batch.append(url)
            if not batch:
                with self._lock:
                    more = sorted(self._script_page_urls)
                    self._script_page_urls = set()
                pending.extend(more)
                if not more:
                    break
                continue
            _children, assets = self._page_round(batch, self.opt.depth)
            saved += len(batch)
            self._asset_rounds(assets)
            try:
                self._manifest_pass(probe=False)
            except Exception:  # a broken manifest must not stop the pass
                pass
            with self._lock:
                more = sorted(self._script_page_urls)
                self._script_page_urls = set()
            pending.extend(more)
        if pending:
            # A stop or the page limit left work here. Keep it so the
            # reserve step can write a pending entry for the next run.
            with self._lock:
                self._script_page_urls.update(pending)
        if saved:
            self._log("info", "Saved %d pages that only a script or manifest names."
                      % saved)

    def _unsafe_page(self, url):
        """True for a script address that a GET can act on."""
        return is_unsafe_page(url)

    # ---- links inside saved files ------------------------------------

    def _hash_route_from(self, value, base_url):
        """The page base and route fragment for one hash link, or None."""
        raw = (value or "").strip()
        if not raw or len(raw) > 2000:
            return None
        try:
            absolute = urljoin(base_url, raw)
        except ValueError:
            return None
        parts = urlsplit(absolute)
        if parts.scheme not in ("http", "https"):
            return None
        if not is_same_host(absolute, self.start_url):
            return None
        fragment = parts.fragment
        if not fragment or fragment[0] not in ("/", "!"):
            return None
        return clean_url(absolute), "#" + fragment

    def _hash_link_pass(self):
        """Change routes that were saved to their static page files.

        The rendered pages keep their hash links during the crawl, because a
        route may be found after the page that links to it. This pass runs
        after all route pages exist, so every link can go to a real file.
        """
        with self._lock:
            paths_map = dict(self._paths)
            bases = dict(self._page_bases)
        with self._manifest_lock:
            entries = {url: dict(entry) for url, entry in self._manifest.items()}

        def effective_base(url):
            return bases.get(url) or clean_url(url)

        route_links = {}
        page_base = {}
        for url, rel in paths_map.items():
            if "#" in url:
                route_links[url] = rel
        for url, rel in route_links.items():
            page_base.setdefault(rel, effective_base(url))
        for url, entry in entries.items():
            rel = entry.get("local_path")
            if not isinstance(rel, str) or not self._safe_rel(rel):
                continue
            if "#" in url:
                route_links.setdefault(url, rel)
                page_base.setdefault(rel, effective_base(url))
            elif entry.get("kind") == "page":
                page_base.setdefault(rel, effective_base(url))
        for url, rel in paths_map.items():
            if "#" not in url and rel.lower().endswith((".html", ".htm", ".xhtml")):
                page_base.setdefault(rel, effective_base(url))
        if not route_links or not page_base:
            return

        changed = 0
        for rel in sorted(page_base):
            if not rel.lower().endswith((".html", ".htm", ".xhtml")):
                continue
            try:
                with open(self._abs_path(rel), "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            if b"#" not in data:
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            base_url = page_base[rel]

            def page_link(value, kind, _rel=rel, _base=base_url):
                if kind != rewrite.PAGE:
                    return None
                item = self._hash_route_from(value, _base)
                if item is None:
                    return None
                target_rel = route_links.get(item[0] + item[1])
                if target_rel is None or not os.path.isfile(self._abs_path(target_rel)):
                    return None
                return paths.href_to(_rel, target_rel)

            new_text = rewrite.rewrite_text(text, rewrite.scan_html(text).refs,
                                            page_link)
            if new_text == text:
                continue
            try:
                self._write(rel, new_text.encode("utf-8"))
            except OSError as exc:
                self._log("warn", "Could not update the hash links in %s: %s"
                          % (rel, exc))
                continue
            changed += 1
        if changed:
            self._log("info", "Made %d page%s with hash links point to static pages."
                      % (changed, "" if changed == 1 else "s"))

    def _local_link_pass(self):
        """Change links that still point online to the saved copy.

        Scripts and data files hold full addresses. A page can be saved
        after the file that links to it, so the link stays online during
        the crawl. This last pass makes those links local.
        """
        existing = set()
        for root, _dirs, names in os.walk(self.site_dir):
            for name in names:
                rel = os.path.relpath(os.path.join(root, name), self.site_dir)
                rel = rel.replace(os.sep, "/")
                if not rel.startswith(".") and rel != MANIFEST_NAME:
                    existing.add(rel)
        if not existing:
            return

        changed = 0
        for rel in sorted(existing):
            ext = posixpath.splitext(rel)[1].lower()
            if ext not in LINK_TEXT_EXTS:
                continue
            try:
                with open(self._abs_path(rel), "rb") as handle:
                    data = handle.read()
            except OSError:
                continue
            if b"http" not in data:
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue  # not UTF-8: never change the bytes of this file

            if ext in (".html", ".htm", ".xhtml"):
                def page_link(value, kind, _rel=rel):
                    if kind == rewrite.BASE:
                        return None
                    return self._local_link(value, _rel, existing)

                new_text = rewrite.rewrite_text(text, rewrite.scan_html(text).refs,
                                                page_link)
                new_text = rewrite.rewrite_script_urls(
                    new_text,
                    lambda value: self._local_link(value, rel, existing,
                                                   allow_origin=False))
            elif ext == ".css":
                new_text = rewrite.rewrite_text(
                    text, rewrite.scan_css(text),
                    lambda value, kind: self._local_link(value, rel, existing,
                                                         allow_origin=False))
            else:
                new_text = rewrite.rewrite_urls(
                    text, lambda value: self._local_link(value, rel, existing,
                                                         False, False))
            if new_text == text:
                continue
            try:
                self._write(rel, new_text.encode("utf-8"))
            except OSError as exc:
                self._log("warn", "Could not update the links in %s: %s" % (rel, exc))
                continue
            changed += 1
        if changed:
            self._log("info", "Made links in %d saved files point to the offline copy."
                      % changed)

    def _local_link(self, value, from_rel, existing, relative=True, allow_origin=True):
        """A local link for a full address, if that file is in the folder."""
        raw = (value or "").strip()
        if not raw.lower().startswith(("http://", "https://")) or len(raw) > 2000:
            return None
        parts = urlsplit(raw)
        if not allow_origin and not parts.path.strip("/"):
            return None  # a bare site address is a base, not a link
        try:
            target_rel = self._url_rel(clean_url(raw))
        except ValueError:
            return None
        if target_rel is None:
            return None
        if target_rel not in existing:
            target_rel = self._page_alias(raw, existing)
            if target_rel is None:
                return None
        if relative:
            return paths.href_to(from_rel, target_rel, parts.fragment)
        href = "/" + target_rel
        if parts.fragment:
            href += "#" + parts.fragment
        return href

    def _page_alias(self, url, existing):
        """The folder form of a page address: '/about' -> 'about/index.html'."""
        parts = urlsplit(url)
        if parts.query or posixpath.splitext(parts.path)[1]:
            return None
        folder = urlunsplit((parts.scheme, parts.netloc,
                             parts.path.rstrip("/") + "/", "", ""))
        rel = self._url_rel(folder)
        return rel if rel is not None and rel in existing else None

    # ---- asset jobs --------------------------------------------------

    def _asset_rounds(self, assets):
        pending = list(assets)
        while pending and not self._stop_event.is_set():
            discovered = []
            workers = max(1, min(self.opt.threads, len(pending)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(self._asset_job, url) for url in pending]
                for future in as_completed(futures):
                    try:
                        discovered.extend(future.result() or [])
                    except Exception as exc:
                        self._record_error("asset", "worker error: %s" % exc)
            pending = [url for url in discovered if url in self._claimed]

    def _asset_job(self, url):
        if self._stop_event.is_set():
            return []
        rel = self._target_rel(url)
        if self._readonly and posixpath.splitext(urlsplit(url).path)[1].lower() in (
                ".js", ".mjs", ".cjs"):
            return []
        fetched = self._fetch(url, conditional=True)
        if fetched is _CHALLENGE:
            self._mark_failed(url, rel)
            return []
        if fetched is _PERMANENT:
            self._mark_failed(url, rel)
            return []
        if fetched is None:
            return []
        if fetched.not_modified:
            self._mark_not_modified(url, rel, fetched)
            self._record_unchanged(url, rel)
            return []

        text = decode_text(fetched.data, fetched.charset)
        script = _is_js(fetched.mime)
        if self._readonly and script:
            return []
        if self.opt.interactive and not script:
            ext = posixpath.splitext(urlsplit(url).path)[1].lower()
            script = ext in (".js", ".mjs", ".cjs")
        if script:
            return self._save_js_text(url, rel, text, fetched.final_url,
                                      fetched=fetched)
        if not _is_css(fetched.mime):
            if self._save_bytes(url, rel, fetched.data):
                self._mark_complete(url, rel, fetched, False)
            return []
        return self._save_css_text(url, rel, text, fetched.final_url,
                                   fetched=fetched)

    def _save_js_text(self, url, rel, text, base_url, fetched=None):
        discovered = []
        manifest = buildmap.is_manifest_url(url)
        self._scan_javascript(text, base_url, rel, discovered,
                              manifest=manifest)
        new_text = rewrite.rewrite_urls(text, self._local_script_url)
        if self.opt.interactive:
            with self._lock:
                endpoints = sorted(self._exercise_endpoints)
            # A shared script can be saved before its page record exists.
            new_text = rewrite.rewrite_external_script(
                new_text, endpoints or list(interactive.RUN_ENDPOINTS), base_url)
        if self._save_text(url, rel, new_text, is_page=False):
            self._mark_complete(url, rel, fetched, False)
        return discovered

    def _save_css_text(self, url, rel, text, base_url, fetched=None):
        refs = rewrite.scan_css(text)
        discovered = []

        def resolve(value, kind):
            item = value.strip()
            if not item or item.startswith(("#", "data:")):
                return None
            try:
                absolute = urljoin(base_url, item)
            except ValueError:
                return None
            parts = urlsplit(absolute)
            if parts.scheme not in ("http", "https"):
                return None
            target = clean_url(absolute)
            self._note_referer(target, self._referer_parent(url))
            same = is_same_host(target, self.start_url)
            if not same and not self.opt.external:
                return absolute
            if not self._robots_ok(target):
                self._note_robots_block(target)
                return absolute
            if not self._is_claimed(target):
                if not self._claim(target, False):
                    return absolute
                discovered.append(target)
            target_rel = self._target_rel(target)
            if kind == rewrite.CSS_CUSTOM:
                return "/" + target_rel
            return paths.href_to(rel, target_rel)

        new_text = rewrite.rewrite_text(text, refs, resolve)
        new_text = rewrite.ensure_css_charset(new_text)
        if self._save_text(url, rel, new_text, is_page=False):
            self._mark_complete(url, rel, fetched, False)
        return discovered
