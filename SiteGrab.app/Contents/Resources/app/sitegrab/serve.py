"""Serve a saved site on 127.0.0.1.

Browsers block ES modules, fetch() and some fonts on file:// pages.
Serving the saved folder over HTTP makes those pages work. With the live
relay, a missing file is asked for from the saved site's own server.
"""

from __future__ import annotations

import json
import mimetypes
import os
import secrets
import tempfile
import threading
import time
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import interactive, java_runner, paths
from . import search as searchmod
from .openers import open_url

MAX_RUN_BODY = 200_000
RELAY_TIMEOUT = 20.0
RELAY_MAX_BYTES = 32 * 1024 * 1024
# Keep this in step with engine.DEFAULT_AGENT; the self-test compares them.
RELAY_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
               "AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/143.0.0.0 Safari/537.36")

_MIME_ALIASES = {
    "application/javascript": "text/javascript",
    "application/x-javascript": "text/javascript",
    "text/ecmascript": "text/javascript",
    "application/ecmascript": "text/javascript",
    "application/xhtml+xml": "text/html",
    "text/xml": "application/xml",
    "application/rss+xml": "application/xml",
    "application/atom+xml": "application/xml",
    "application/ld+json": "application/json",
    "application/x-json": "application/json",
    "text/x-json": "application/json",
}

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".wasm": "application/wasm",
    ".webmanifest": "application/manifest+json",
    ".jsonld": "application/ld+json",
    ".glb": "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".ktx2": "image/ktx2",
    ".hdr": "image/vnd.radiance",
    ".exr": "image/x-exr",
    ".bin": "application/octet-stream",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".eot": "application/vnd.ms-fontobject",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".apng": "image/apng",
    ".ico": "image/x-icon",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".ogv": "video/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".vtt": "text/vtt; charset=utf-8",
    ".pdf": "application/pdf",
}


def content_type(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in MIME_TYPES:
        return MIME_TYPES[ext]
    guessed, _ = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def _marker_data(root):
    marker = os.path.join(root, ".sitegrab")
    try:
        with open(marker, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _marker_start(root):
    start = _marker_data(root).get("start")
    if not isinstance(start, str) or not start:
        return ""
    candidate = os.path.join(root, *start.split("/"))
    return candidate if os.path.isfile(candidate) else ""


def _origin_key(url):
    """The scheme, host and port of an address, for a same-site check."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return (parts.scheme.lower(), parts.hostname.lower(), port)


def _origin_from_url(url):
    key = _origin_key(url)
    if key is None:
        return ""
    scheme, host, port = key
    if ":" in host and not host.startswith("["):
        host = "[" + host + "]"
    default_port = 443 if scheme == "https" else 80
    if port != default_port:
        host = "%s:%d" % (host, port)
    return "%s://%s" % (scheme, host)


def relay_origin(root):
    """The live address of a saved site, or an empty string."""
    url = _marker_data(root).get("url")
    if not isinstance(url, str):
        return ""
    return _origin_from_url(url.strip())


class _SameOriginRedirect(HTTPRedirectHandler):
    """Follow a redirect only when it stays on the saved site."""

    def __init__(self, origin):
        super().__init__()
        self.origin = _origin_key(origin)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin_key(newurl) != self.origin:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _safe_header(value):
    value = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return value[:1000]


def _cookie_header(cookies, url, default_host=""):
    """Build a Cookie header for one address, and nothing else."""
    if not cookies:
        return ""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    secure = parts.scheme == "https"
    now = time.time()
    values = []
    for cookie in cookies:
        if not isinstance(cookie, dict):
            continue
        name = cookie.get("name")
        value = cookie.get("value")
        if not isinstance(name, str) or not name or value is None:
            continue
        domain = str(cookie.get("domain") or "").strip().lower().lstrip(".")
        if domain:
            if host != domain and not host.endswith("." + domain):
                continue
        elif default_host and host != default_host.lower():
            continue
        cookie_path = str(cookie.get("path") or "/")
        if cookie_path and not path.startswith(cookie_path):
            continue
        if cookie.get("secure") and not secure:
            continue
        expires = cookie.get("expires")
        try:
            if expires is not None and float(expires) > 0 and float(expires) < now:
                continue
        except (TypeError, ValueError):
            pass
        clean = str(value).replace("\r", "").replace("\n", "")[:4000]
        values.append("%s=%s" % (name[:200], clean))
    return "; ".join(values)[:8192]


def _mime_kind(value):
    base = (value or "").split(";", 1)[0].strip().lower()
    return _MIME_ALIASES.get(base, base)


def _relay_cache_path(root, url, ctype, rel=""):
    """The local file for a relayed reply, when its type fits the name."""
    rel = rel or paths.url_to_relpath(url)
    parts = [part for part in rel.replace("\\", "/").split("/") if part]
    if not parts or any(part in (".", "..") for part in parts):
        return ""
    full = os.path.join(root, *parts)
    real_root = os.path.realpath(root)
    parent = os.path.realpath(os.path.dirname(full))
    try:
        if os.path.commonpath([real_root, parent]) != real_root:
            return ""
    except ValueError:
        return ""
    wanted = _mime_kind(ctype)
    stored = _mime_kind(content_type(full))
    if not wanted or wanted != stored:
        return ""
    return full


def _relay_path_map(root):
    """Local file names back to the addresses that a saved page knows."""
    saved = _marker_data(root).get("paths")
    if not isinstance(saved, dict):
        return {}
    out = {}
    for url, rel in saved.items():
        if isinstance(url, str) and isinstance(rel, str) and rel:
            out[rel] = url
    return out


def _save_relay_reply(root, url, data, ctype, rel=""):
    """Keep a live reply, so the next open works without the origin."""
    full = _relay_cache_path(root, url, ctype, rel=rel)
    if not full or os.path.exists(full):
        return
    folder = os.path.dirname(full)
    temporary = ""
    try:
        os.makedirs(folder, exist_ok=True)
        handle, temporary = tempfile.mkstemp(prefix=".sitegrab-relay-", dir=folder)
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temporary, full)
        temporary = ""
    except OSError:
        pass
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def find_start(root):
    root = os.path.abspath(root)
    marked = _marker_start(root)
    if marked:
        return marked
    for name in ("index.html", "index.htm"):
        candidate = os.path.join(root, name)
        if os.path.isfile(candidate):
            return candidate
    return ""


def _range_values(header, size):
    """Return (status, start, end) for a byte range, or None if it is bad."""
    start = 0
    end = size - 1
    status = 200
    header = (header or "").strip()
    if header.lower().startswith("bytes=") and size > 0:
        value = header[6:].split(",", 1)[0].strip()
        first, sep, last = value.partition("-")
        try:
            if first:
                start = int(first)
                end = int(last) if last else size - 1
            elif last:
                length = int(last)
                start = max(0, size - length)
                end = size - 1
            else:
                raise ValueError
            if start < 0 or end < start:
                raise ValueError
            end = min(end, size - 1)
            status = 206
        except ValueError:
            return None
    return status, start, end


_CSP_META_VALUES = ("content-security-policy", "content-security-policy-report-only")


class _ViewerTagScanner(HTMLParser):
    """Find CSP meta tags and a safe place for the viewer script tag."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.csp_tags = []
        self.head_end = None
        self.body_end = None
        self.html_end = None

    def handle_starttag(self, tag, attrs):
        if (tag or "").lower() != "meta":
            return
        values = {}
        for name, value in attrs:
            values[(name or "").lower()] = value or ""
        if values.get("http-equiv", "").strip().lower() in _CSP_META_VALUES:
            raw = self.get_starttag_text() or ""
            if raw:
                self.csp_tags.append((self.getpos(), len(raw)))

    def handle_endtag(self, tag):
        tag = (tag or "").lower()
        pos = self.getpos()
        if tag == "head" and self.head_end is None:
            self.head_end = pos
        elif tag == "body" and self.body_end is None:
            self.body_end = pos
        elif tag == "html" and self.html_end is None:
            self.html_end = pos


def _replace_token(body, token):
    if not token:
        return body
    placeholder = interactive.TOKEN_PLACEHOLDER.encode("ascii")
    if placeholder not in body:
        return body
    return body.replace(placeholder, token.encode("ascii"))


def prepare_viewer_html(body, token=""):
    """Add the viewer search script and remove saved CSP meta tags.

    HTML is parsed as latin-1 so byte offsets stay exact and non-UTF-8
    pages are not damaged. Tags inside scripts, styles and comments are
    skipped by the HTML parser.
    """
    if isinstance(body, str):
        body = body.encode("utf-8")
    body = bytes(body)
    body = _replace_token(body, token)
    text = body.decode("latin-1")
    scanner = _ViewerTagScanner()
    try:
        scanner.feed(text)
        scanner.close()
    except Exception:
        return body if searchmod.VIEWER_SNIPPET in body else body + b"\n" + searchmod.VIEWER_SNIPPET
    starts = [0]
    index = text.find("\n")
    while index >= 0:
        starts.append(index + 1)
        index = text.find("\n", index + 1)

    def offset(pos):
        line, column = pos
        if line < 1 or line > len(starts):
            return None
        return starts[line - 1] + column

    edits = []
    for pos, length in scanner.csp_tags:
        start = offset(pos)
        if start is not None and 0 <= start <= len(body):
            edits.append((start, min(len(body), start + length), b""))
    if searchmod.VIEWER_SNIPPET not in body:
        insertion = None
        for pos in (scanner.head_end, scanner.body_end, scanner.html_end):
            if pos is not None:
                insertion = offset(pos)
                if insertion is not None:
                    break
        if insertion is None:
            edits.append((len(body), len(body), b"\n" + searchmod.VIEWER_SNIPPET))
        else:
            edits.append((insertion, insertion, searchmod.VIEWER_SNIPPET))
    if not edits:
        return body
    edits.sort(key=lambda item: (item[0], item[1]), reverse=True)
    result = body
    for start, end, replacement in edits:
        result = result[:start] + replacement + result[end:]
    return result


def _make_handler(root, isolate=False, token="", relay_origin="", fallback="",
                  read_only=False, cookies=None):
    run_lock = threading.Lock()
    relay_paths = _relay_path_map(root) if relay_origin else {}
    cookie_list = list(cookies or [])

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "SiteGrabViewer"

        def log_message(self, fmt, *args):
            pass

        def _host_ok(self):
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            return host in ("127.0.0.1", "localhost")

        def _resolve(self):
            split = urlsplit(self.path)
            text = unquote(split.path or "/").replace("\\", "/")
            if "\x00" in text:
                return None
            parts = [part for part in text.split("/") if part not in ("", ".")]
            if any(part == ".." for part in parts):
                return None
            full = os.path.join(root, *parts) if parts else root
            real_root = os.path.realpath(root)
            candidates = []
            if os.path.isdir(full):
                candidates.append(os.path.join(full, "index.html"))
                candidates.append(os.path.join(full, "index.htm"))
            else:
                candidates.append(full)
                if not os.path.splitext(full)[1]:
                    candidates.append(full + ".html")
                if split.query:
                    saved = paths.url_to_relpath((split.path or "/") + "?" + split.query)
                    candidates.append(os.path.join(root, *saved.split("/")))
            for candidate in candidates:
                if not os.path.isfile(candidate):
                    continue
                real_candidate = os.path.realpath(candidate)
                try:
                    if os.path.commonpath([real_root, real_candidate]) != real_root:
                        continue
                except ValueError:
                    continue
                return real_candidate
            return None

        def _not_found(self, head):
            body = b"SiteGrab: file not found\n"
            self._send_body(404, "text/plain; charset=utf-8", body, head)

        def _send_body(self, status, ctype, body, head=False):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if isolate:
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
            self.end_headers()
            if head:
                return
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _token_ok(self):
            if not token:
                return False
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            given = (query.get("sitegrab_token") or [""])[0]
            if not given:
                given = self.headers.get("X-SiteGrab") or ""
            return bool(given) and secrets.compare_digest(given, token)

        def _origin_ok(self):
            """Keep a remote page from posting through a local saved page."""
            server_port = getattr(self.server, "server_address", ("", 0))[1]
            for header in ("Origin", "Referer"):
                value = (self.headers.get(header) or "").strip()
                if not value:
                    continue
                try:
                    parts = urlsplit(value)
                    port = parts.port
                except ValueError:
                    return False
                host = (parts.hostname or "").lower()
                if not host or host not in ("127.0.0.1", "localhost"):
                    return False
                if port is None:
                    port = 443 if parts.scheme == "https" else 80
                if port != server_port:
                    return False
            return True

        def _relay_refused(self, head, message):
            self._send_body(403, "text/plain; charset=utf-8",
                            ("SiteGrab relay: " + message + "\n").encode("utf-8"),
                            head)

        def _relay_failed(self, head, message, status=502):
            self._send_body(status, "text/plain; charset=utf-8",
                            ("SiteGrab relay: " + message + "\n").encode("utf-8"),
                            head)

        def _relay(self, head):
            """Fetch a missing path from the saved site's own live server."""
            split = urlsplit(self.path)
            if not split.path.startswith("/"):
                self._relay_failed(head, "the request path is not valid.", 400)
                return
            request_rel = unquote(split.path).lstrip("/")
            target = relay_origin + split.path
            cache_rel = ""
            if split.query:
                target += "?" + split.query
            mapped = relay_paths.get(request_rel)
            if isinstance(mapped, str):
                parts = urlsplit(mapped)
                if _origin_key(mapped) == _origin_key(relay_origin):
                    target = urlunsplit((parts.scheme, parts.netloc, parts.path,
                                         parts.query, ""))
                    cache_rel = request_rel
            if not self._origin_ok():
                self._relay_refused(head, "cross-site request refused.")
                return
            fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if fetch_site == "cross-site":
                self._relay_refused(head, "cross-site request refused.")
                return
            headers = {
                "User-Agent": RELAY_AGENT,
                "Accept": _safe_header(self.headers.get("Accept")) or "*/*",
                "Accept-Encoding": "identity",
            }
            service_worker = _safe_header(self.headers.get("Service-Worker"))
            if service_worker:
                headers["Service-Worker"] = service_worker
            cookie = _cookie_header(cookie_list, target,
                                    urlsplit(relay_origin).hostname or "")
            if cookie:
                headers["Cookie"] = cookie
            request = Request(target, headers=headers, method="GET")
            opener = build_opener(_SameOriginRedirect(relay_origin))
            try:
                with opener.open(request, timeout=RELAY_TIMEOUT) as response:
                    reply_type = _safe_header(response.headers.get("Content-Type"))
                    if not reply_type:
                        reply_type = content_type(urlsplit(target).path)
                    data = response.read(RELAY_MAX_BYTES + 1)
                    if len(data) > RELAY_MAX_BYTES:
                        self._relay_failed(head, "the reply is too large.")
                        return
                    encoding = _safe_header(response.headers.get("Content-Encoding"))
                    if not head and data and encoding.lower() in ("", "identity"):
                        _save_relay_reply(root, target, data, reply_type, rel=cache_rel)
                    self.send_response(200)
                    self.send_header("Content-Type", reply_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-SiteGrab-Relay", "live")
                    if encoding:
                        self.send_header("Content-Encoding", encoding)
                    allowed = _safe_header(response.headers.get("Service-Worker-Allowed"))
                    if allowed:
                        self.send_header("Service-Worker-Allowed", allowed)
                    self.end_headers()
                    if not head and data:
                        try:
                            self.wfile.write(data)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
            except HTTPError as exc:
                try:
                    if exc.code in (301, 302, 303, 307, 308):
                        location = _safe_header(exc.headers.get("Location"))
                        if location:
                            self.send_response(exc.code)
                            self.send_header("Location", location)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                    if exc.code in (404, 410):
                        self._relay_failed(head, "the live site has no such file.", 404)
                    else:
                        self._relay_failed(head, "the live site refused the request.")
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
            except (URLError, OSError, ValueError):
                self._relay_failed(head, "the live site did not answer. Check your connection.")

        def _viewer_html_page(self, full, head):
            """Serve an HTML page with the saved-site search box added."""
            try:
                with open(full, "rb") as handle:
                    body = handle.read()
            except OSError:
                self._not_found(head)
                return
            body = prepare_viewer_html(body, token)
            size = len(body)
            parsed = _range_values(self.headers.get("Range"), size)
            if parsed is None:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status, start, end = parsed
            length = (end - start + 1) if size > 0 else 0
            self.send_response(status)
            self.send_header("Content-Type", content_type(full))
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            if isolate:
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            if head or length == 0:
                return
            try:
                self.wfile.write(body[start:end + 1])
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _interactive_page(self, full, head):
            if not token:
                return False
            ctype = content_type(full)
            if not ctype.startswith(("text/javascript", "application/javascript")):
                return False
            try:
                with open(full, "rb") as handle:
                    body = handle.read()
            except OSError:
                return False
            placeholder = interactive.TOKEN_PLACEHOLDER.encode("ascii")
            if placeholder not in body:
                return False
            body = _replace_token(body, token)
            self._send_body(200, ctype, body, head)
            return True

        def _fallback_file(self):
            if not fallback:
                return None
            parts = [part for part in fallback.split("/") if part not in ("", ".")]
            if any(part == ".." for part in parts):
                return None
            candidate = os.path.join(root, *parts)
            if not os.path.isfile(candidate):
                return None
            real_root = os.path.realpath(root)
            real_candidate = os.path.realpath(candidate)
            try:
                if os.path.commonpath([real_root, real_candidate]) != real_root:
                    return None
            except ValueError:
                return None
            return candidate

        def _wants_fallback(self):
            if not fallback:
                return False
            accept = (self.headers.get("Accept") or "").lower()
            if "text/html" not in accept:
                return False
            path = urlsplit(self.path).path
            if path.endswith("/"):
                return True
            return not os.path.splitext(path)[1]

        def _respond(self, head):
            if not self._host_ok():
                body = b"SiteGrab: bad host\n"
                self.send_response(403)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if not head:
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                return
            request_path = urlsplit(self.path).path
            if request_path == searchmod.VIEWER_SCRIPT_PATH:
                self._send_body(200, "text/javascript; charset=utf-8",
                                searchmod.VIEWER_JS.encode("utf-8"), head)
                return
            if request_path == searchmod.VIEWER_INDEX_PATH:
                self._send_body(200, "application/json; charset=utf-8",
                                searchmod.index_response(root), head)
                return
            full = self._resolve()
            if not full and self._wants_fallback():
                full = self._fallback_file()
            if not full:
                if relay_origin:
                    self._relay(head)
                else:
                    self._not_found(head)
                return
            base_type = content_type(full).split(";", 1)[0].strip().lower()
            if base_type in ("text/html", "application/xhtml+xml"):
                self._viewer_html_page(full, head)
                return
            if self._interactive_page(full, head):
                return
            try:
                size = os.path.getsize(full)
            except OSError:
                self._not_found(head)
                return
            parsed = _range_values(self.headers.get("Range"), size)
            if parsed is None:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status, start, end = parsed
            length = (end - start + 1) if size > 0 else 0
            self.send_response(status)
            self.send_header("Content-Type", content_type(full))
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            if isolate:
                # Opt-in headers for SharedArrayBuffer in threaded Wasm builds.
                self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
            if status == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            if head or length == 0:
                return
            try:
                with open(full, "rb") as handle:
                    handle.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = handle.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            self._respond(head=False)

        def do_HEAD(self):
            self._respond(head=True)

        def do_POST(self):
            if not self._host_ok():
                self._send_body(403, "text/plain; charset=utf-8", b"Bad host\n")
                return
            if urlsplit(self.path).path != interactive.LOCAL_RUN_PATH:
                if read_only:
                    try:
                        length = int(self.headers.get("Content-Length") or 0)
                    except (TypeError, ValueError):
                        length = -1
                    if length < 0 or length > MAX_RUN_BODY:
                        self._send_body(413, "text/plain; charset=utf-8",
                                        b"Form too large\n")
                        return
                    if length:
                        self.rfile.read(length)
                    body = (b"<!doctype html><html><head><meta charset=\"utf-8\">"
                            b"<title>SiteGrab</title></head><body>"
                            b"<h1>This form was not sent.</h1>"
                            b"<p>You are reading a saved copy. Use the live site "
                            b"to send this form.</p></body></html>")
                    self._send_body(200, "text/html; charset=utf-8", body)
                    return
                self._send_body(404, "text/plain; charset=utf-8", b"Not found\n")
                return
            if not self._token_ok() or not self._origin_ok():
                self._send_body(403, "text/plain; charset=utf-8", b"Forbidden\n")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                self._send_body(400, "text/plain; charset=utf-8",
                                b"Bad Content-Length\n")
                return
            if length <= 0:
                self._send_body(400, "text/plain; charset=utf-8", b"No form data\n")
                return
            if length > MAX_RUN_BODY:
                self._send_body(413, "text/plain; charset=utf-8", b"Too large\n")
                return
            raw = self.rfile.read(length)
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            page = (query.get("page") or [""])[0]
            fields = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
            if not page:
                page = (fields.get("page") or [""])[0]
            problem_id = (fields.get("id") or [""])[0]
            spec = interactive.load_sidecar(root, page) if page else None
            if spec is None:
                spec = interactive.find_sidecar_by_problem(root, problem_id)
            if spec is None:
                self._send_body(404, "text/plain; charset=utf-8",
                                b"No saved tests for this page\n")
                return
            code_field = str(spec.get("code_field") or "code")
            code = (fields.get(code_field) or [""])[0]
            if not code.strip():
                self._send_body(400, "text/plain; charset=utf-8", b"No code\n")
                return
            if len(code) > MAX_RUN_BODY:
                self._send_body(413, "text/plain; charset=utf-8", b"Code too large\n")
                return
            try:
                with run_lock:
                    result = java_runner.run_tests(spec, code)
                body = interactive.format_result_html(spec, result).encode("utf-8")
                self._send_body(200, "text/html; charset=utf-8", body)
            except Exception as exc:
                self._send_body(500, "text/plain; charset=utf-8",
                                ("Local runner error: %s\n" % exc).encode("utf-8"))

    return Handler


def start_viewer(root, port=0, exact=False, isolate=False, token=None, relay=False,
                 relay_target="", fallback="", read_only=False, cookies_file=""):
    """Start a local server for a saved site. Returns (server, port)."""
    root = os.path.abspath(os.path.expanduser(root))
    if not os.path.isdir(root):
        raise ValueError("That saved site folder is not there.")
    if not read_only:
        try:
            with open(os.path.join(root, ".sitegrab"), encoding="utf-8") as handle:
                if json.load(handle).get("read_only") is True:
                    read_only = True
        except (OSError, ValueError, AttributeError):
            pass
    fallback = str(fallback or "").replace("\\", "/").strip()
    if fallback:
        parts = [part for part in fallback.split("/") if part not in ("", ".")]
        if any(part == ".." for part in parts):
            raise ValueError("The start file must stay inside the folder.")
        if not os.path.isfile(os.path.join(root, *parts)):
            raise ValueError("The start file is not in the folder.")
        fallback = "/".join(parts)
    origin = ""
    if relay:
        origin = (_origin_from_url(relay_target) if relay_target
                  else relay_origin(root))
        if relay_target and not origin:
            raise ValueError("The relay target must be an http or https address.")
        if not origin:
            raise ValueError("Live relay needs a saved site folder with its site address.")
    cookies = []
    if cookies_file:
        if not relay:
            raise ValueError("Cookies are only used with the live relay.")
        try:
            from .render import load_state
            state = load_state(cookies_file, urlsplit(origin).hostname or "")
        except Exception as exc:
            raise ValueError("Cannot read the cookies file: %s" % exc) from exc
        cookies = state.get("cookies") or []
    if token is None:
        token = secrets.token_urlsafe(24)
    handler = _make_handler(root, isolate=isolate, token=token,
                            relay_origin=origin, fallback=fallback,
                            read_only=read_only, cookies=cookies)
    if exact:
        candidates = [port]
    else:
        candidates = range(port, port + 20) if port else [0]
    server = None
    last_error = None
    for candidate in candidates:
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), handler)
            break
        except OSError as exc:
            last_error = exc
    if server is None:
        raise ValueError("Cannot start the local viewer: %s" % last_error)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="sitegrab-viewer", daemon=True)
    thread.start()
    return server, int(server.server_address[1])


def stop_viewer(server):
    try:
        server.shutdown()
    except Exception:
        pass
    try:
        server.server_close()
    except Exception:
        pass


def site_url(root, start_file, port, host="127.0.0.1"):
    base = "http://%s:%d/" % (host, port)
    if not start_file:
        return base
    try:
        rel = os.path.relpath(start_file, root).replace(os.sep, "/")
    except ValueError:
        return base
    if rel.startswith("../"):
        return base
    return base + quote(rel, safe="/")


def serve_cli(target, port=8080, open_browser=False, host="127.0.0.1",
              exact_port=False, isolate=False, relay=False):
    """Serve a folder from the command line until Control-C."""
    target = os.path.abspath(os.path.expanduser(target))
    if os.path.isfile(target):
        root, start = os.path.dirname(target), target
    elif os.path.isdir(target):
        root, start = target, find_start(target)
    else:
        print("SiteGrab: that path is not there.")
        return 1
    try:
        server, chosen = start_viewer(root, port, exact=exact_port, isolate=isolate,
                                      relay=relay)
    except ValueError as exc:
        if exact_port and port:
            print("SiteGrab: port %d is in use or cannot be used. "
                  "Use --port N for another port." % port)
        else:
            print("SiteGrab: %s" % exc)
        return 1
    url = site_url(root, start, chosen, host=host)
    print("Serving %s" % root, flush=True)
    print("Open:  %s" % url, flush=True)
    if isolate:
        print("Cross-origin isolation: on.", flush=True)
    if relay:
        print("Relay: live files come from %s." % relay_origin(root), flush=True)
    if not start:
        print("No index.html or .sitegrab start page was found in this folder.",
              flush=True)
    print("Press Control-C to stop.", flush=True)
    if open_browser:
        open_url(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        stop_viewer(server)
    return 0
