"""Render pages in headless Chrome, and save the files the browser loads.

The normal crawl reads HTML, styles and scripts. That misses text and files
that a page builds in the browser. This module starts the Chrome that is
already on the Mac and controls it with the DevTools protocol, so SiteGrab
still needs no extra package.

It is opt-in: a run without ``render_js`` never imports or starts Chrome.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

BROWSER_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)

# One frame or response above this size is not kept. Chrome holds response
# bodies in memory until the next page, so a smaller cap is safer.
MAX_RESOURCE_BYTES = 64 * 1024 * 1024
DEFAULT_ACCEPT_LANGUAGE = "en-US,en;q=0.9"

_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

_DOM_EXPRESSION = (
    "(() => {"
    " const doctype = document.doctype;"
    " const root = document.documentElement;"
    " if (!root) { return ''; }"
    " const head = doctype ? '<!DOCTYPE ' + doctype.name + '>' : '';"
    " return head + root.outerHTML;"
    "})()"
)

_SCROLL_METRICS_EXPRESSION = (
    "(() => {"
    " const root = document.scrollingElement || document.documentElement;"
    " const view = window.innerHeight || 800;"
    " const total = Math.max(root ? root.scrollHeight : 0,"
    "   document.body ? document.body.scrollHeight : 0);"
    " const y = window.scrollY || (root ? root.scrollTop : 0) || 0;"
    " return {y: Math.round(y), view: view, total: total};"
    "})()"
)

_SCROLL_SETTLE_SECONDS = 0.2
_SCROLL_VIEWPORT_FRACTION = 0.85
_SCROLL_MIN_STEP_PX = 200.0


def _hash_target(url, hash_route):
    """The page address with one hash route, for a fresh page load."""
    value = str(hash_route or "").strip()
    if not value:
        return url
    if value.startswith(("http://", "https://")):
        value = urlsplit(value).fragment
    elif value.startswith("#"):
        value = value[1:]
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, value))


class RenderError(Exception):
    """Chrome is missing, stopped, or did not answer."""


class NavigateError(RenderError):
    """The page address itself did not load, so a second try will not help."""


def find_browser(explicit=""):
    """The Chrome program to use, or an empty string when there is none."""
    if explicit:
        path = os.path.expanduser(explicit)
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            raise RenderError("There is no browser at %s. Check the path." % path)
        return path
    candidates = []
    env = os.environ.get("SITEGRAB_CHROME", "").strip()
    if env:
        candidates.append(os.path.expanduser(env))
    candidates.extend(BROWSER_CANDIDATES)
    for path in candidates:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def load_state(path, default_domain=""):
    """Read a cookies or storage-state JSON file.

    The file can be a browser storage-state file (``{"cookies": [...],
    "origins": [...]}``), a list of cookie objects, or one cookie object.
    """
    path = os.path.abspath(os.path.expanduser(path))
    try:
        with open(path, "rb") as handle:
            data = json.loads(handle.read().decode("utf-8", "replace"))
    except OSError as exc:
        raise RenderError("Cannot read the cookies file: %s" % exc) from exc
    except ValueError as exc:
        raise RenderError("The cookies file is not JSON: %s" % exc) from exc

    origins = {}
    if isinstance(data, dict):
        raw_cookies = data.get("cookies")
        if raw_cookies is None:
            raw_cookies = [data]
        for entry in data.get("origins") or []:
            if not isinstance(entry, dict):
                continue
            origin = str(entry.get("origin") or "").rstrip("/")
            items = entry.get("localStorage") or []
            if origin and isinstance(items, list):
                pairs = []
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get("name"), str):
                        pairs.append((item["name"], str(item.get("value") or "")))
                if pairs:
                    origins[origin] = pairs
    elif isinstance(data, list):
        raw_cookies = data
    else:
        raise RenderError("The cookies file must hold a JSON list or object.")

    if not isinstance(raw_cookies, list):
        raise RenderError("The cookies file has no cookie list in it.")

    cookies = []
    for raw in raw_cookies:
        cookie = _cookie(raw, default_domain)
        if cookie:
            cookies.append(cookie)
    return {"cookies": cookies, "origins": origins}


def _cookie(raw, default_domain):
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    value = raw.get("value")
    if not isinstance(name, str) or not name or value is None:
        return None
    cookie = {"name": name, "value": str(value), "path": str(raw.get("path") or "/")}
    domain = str(raw.get("domain") or raw.get("host") or default_domain or "").strip()
    domain = domain.lstrip(".")
    if domain:
        cookie["domain"] = domain
    expires = raw.get("expires", raw.get("expirationDate"))
    try:
        if expires is not None and float(expires) > 0:
            cookie["expires"] = float(expires)
    except (TypeError, ValueError):
        pass
    if raw.get("httpOnly"):
        cookie["httpOnly"] = True
    if raw.get("secure"):
        cookie["secure"] = True
    same_site = str(raw.get("sameSite") or "").strip().lower()
    for name_value, chrome_value in (("lax", "Lax"), ("strict", "Strict"),
                                     ("none", "None"), ("no_restriction", "None")):
        if same_site == name_value:
            cookie["sameSite"] = chrome_value
            break
    return cookie


def _local_storage_script(origins):
    if not origins:
        return ""
    payload = {origin: [{"name": name, "value": value} for name, value in pairs]
               for origin, pairs in origins.items()}
    dump = json.dumps(payload, ensure_ascii=True)
    return (
        "(() => {"
        " const data = %s;"
        " const pairs = data[location.origin] || [];"
        " for (const item of pairs) {"
        "  try { localStorage.setItem(item.name, item.value); } catch (err) {}"
        " }"
        "})();" % dump
    )


class _WebSocket:
    """A small WebSocket client, enough for the DevTools protocol."""

    def __init__(self, url, timeout=10.0):
        parts = urlsplit(url)
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 80
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        request = (
            "GET %s HTTP/1.1\r\n"
            "Host: %s:%d\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        ) % (path, host, port, key)
        self._sock.sendall(request.encode("ascii"))
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise RenderError("Chrome closed the control connection.")
            data += chunk
            if len(data) > 65536:
                raise RenderError("Chrome sent a control reply that is too long.")
        head, _, rest = data.partition(b"\r\n\r\n")
        first = head.split(b"\r\n", 1)[0]
        if b" 101 " not in first:
            raise RenderError("Chrome refused the control connection (%s)."
                              % first.decode("utf-8", "replace"))
        self._buf = bytearray(rest)
        self._closed = False

    def send(self, text):
        self._frame(0x1, text.encode("utf-8"))

    def _frame(self, opcode, payload):
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _read_exact(self, size, deadline):
        while len(self._buf) < size:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError("Chrome did not answer in time.")
            self._sock.settimeout(min(left, 5.0))
            try:
                chunk = self._sock.recv(max(4096, min(1 << 20, size - len(self._buf))))
            except socket.timeout:
                raise TimeoutError("Chrome did not answer in time.")
            if not chunk:
                raise RenderError("Chrome closed the page connection.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:size])
        del self._buf[:size]
        return out

    def recv(self, deadline):
        chunks = []
        while True:
            first, second = self._read_exact(2, deadline)
            fin = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2, deadline))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8, deadline))[0]
            if length > 128 * 1024 * 1024:
                raise RenderError("Chrome sent a message that is too large.")
            mask = self._read_exact(4, deadline) if masked else b""
            payload = self._read_exact(length, deadline) if length else b""
            if mask:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if opcode == 0x8:
                raise RenderError("Chrome closed the page connection.")
            if opcode == 0x9:
                self._frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8", "replace")

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._frame(0x8, b"")
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


class _Session:
    def __init__(self, ws, timeout):
        self.ws = ws
        self.timeout = timeout
        self.next_id = 0
        self.pending = {}
        self.ignored = set()
        self.handler = None
        self.pause_handler = None

    def call(self, method, params=None, timeout=None):
        ident = self.next_id
        self.next_id += 1
        box = {}
        self.pending[ident] = box
        try:
            self.ws.send(json.dumps({"id": ident, "method": method,
                                     "params": params or {}}))
            deadline = time.time() + (timeout or self.timeout)
            while "reply" not in box:
                try:
                    self._pump(deadline)
                except TimeoutError:
                    raise RenderError("Chrome did not answer in time (%s)." % method)
        finally:
            self.pending.pop(ident, None)
        reply = box["reply"]
        error = reply.get("error")
        if error:
            raise RenderError("%s: %s" % (method, error.get("message") or error))
        return reply.get("result") or {}

    def _pump(self, deadline):
        message = self.ws.recv(deadline)
        try:
            data = json.loads(message)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        if "id" in data:
            if data["id"] in self.ignored:
                self.ignored.discard(data["id"])
                return
            box = self.pending.get(data["id"])
            if box is not None:
                box["reply"] = data
            return
        if data.get("method") == "Fetch.requestPaused":
            if self.pause_handler is not None:
                try:
                    self.pause_handler(data.get("params") or {})
                except Exception:
                    pass
            return
        if self.handler is not None:
            try:
                self.handler(data)
            except Exception:
                pass

    def send_nowait(self, method, params=None):
        """Send a command and do not wait for its reply.

        This is used inside the read loop, where waiting would stop the
        read of the page that waits for the command.
        """
        ident = self.next_id
        self.next_id += 1
        self.ignored.add(ident)
        self.ws.send(json.dumps({"id": ident, "method": method,
                                 "params": params or {}}))

    def pump(self, timeout):
        try:
            self._pump(time.time() + max(0.01, timeout))
        except TimeoutError:
            return False
        return True


class Rendered:
    __slots__ = ("html", "final_url", "resources")

    def __init__(self, html, final_url, resources):
        self.html = html
        self.final_url = final_url
        self.resources = resources


class Renderer:
    """One Chrome window, started on demand, used for every page."""

    def __init__(self, browser_path="", timeout=30.0, idle=1.0, cookies_file="",
                 start_url="", on_log=None, max_file_mb=200, user_agent="",
                 scroll=False):
        self.browser_path = find_browser(browser_path)
        self.user_agent = (str(user_agent or "")).strip()
        self.timeout = max(5.0, float(timeout))
        self.idle = min(max(0.2, float(idle)), 20.0)
        self.scroll = bool(scroll)
        self.on_log = on_log or (lambda level, message: None)
        self.max_bytes = min(MAX_RESOURCE_BYTES,
                             max(1, int(max_file_mb)) * 1024 * 1024)
        self._lock = threading.RLock()
        self._proc = None
        self._err_text = ""
        self._log_reader = None
        self._profile = ""
        self._port = 0
        self._ws = None
        self._session = None
        self._started = False
        self._closed = False
        self._blocker = False
        host = urlsplit(start_url).hostname or ""

        self._state = {"cookies": [], "origins": {}}
        if cookies_file:
            self._state = load_state(cookies_file, host)

    def start(self):
        with self._lock:
            self._ensure_started()
        return self

    def _ensure_started(self):
        if self._started:
            return
        if self._closed:
            raise RenderError("The browser was closed.")
        self._launch()
        ws_url = self._new_tab()
        self._ws = _WebSocket(ws_url, timeout=10.0)
        self._session = _Session(self._ws, self.timeout)
        self._session.call("Page.enable")
        self._session.call("Network.enable", {
            "maxTotalBufferSize": 256 * 1024 * 1024,
            "maxResourceBufferSize": self.max_bytes,
        })
        self._session.call("Network.setCacheDisabled", {"cacheDisabled": True})
        if self.user_agent:
            try:
                self._session.call("Network.setUserAgentOverride", {
                    "userAgent": self.user_agent,
                    "acceptLanguage": DEFAULT_ACCEPT_LANGUAGE,
                    "platform": "MacIntel",
                })
            except RenderError as exc:
                self.on_log("warn", "Chrome did not take the custom User-Agent: %s"
                            % exc)
        try:
            self._session.call("Network.setBypassServiceWorker", {"bypass": True})
        except RenderError:
            pass
        self._enable_blocker()
        cookies = self._state.get("cookies") or []
        if cookies:
            try:
                self._session.call("Network.setCookies", {"cookies": cookies})
            except RenderError as exc:
                raise RenderError("Chrome did not take the cookies: %s" % exc) from exc
            self.on_log("info", "Cookies loaded: %d." % len(cookies))
        script = _local_storage_script(self._state.get("origins") or {})
        if script:
            self._session.call("Page.addScriptToEvaluateOnNewDocument",
                               {"source": script})
        self._started = True

    def _launch(self):
        if not self.browser_path:
            raise RenderError(
                "Render mode needs Google Chrome. Install Chrome, or set "
                "--browser to its path.")
        self._profile = tempfile.mkdtemp(prefix="sitegrab-chrome-")
        args = [
            self.browser_path,
            "--headless=new",
            "--remote-debugging-port=0",
            "--user-data-dir=" + self._profile,
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-extensions",
            "--disable-notifications",
            "--metrics-recording-only",
            "--mute-audio",
            "--hide-scrollbars",
            "--use-mock-keychain",
            "--password-store=basic",
            "--window-size=1280,900",
            "about:blank",
        ]
        try:
            self._proc = subprocess.Popen(
                args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, close_fds=True)
        except OSError as exc:
            self._cleanup_profile()
            raise RenderError("Cannot start Chrome: %s" % exc) from exc
        self._log_reader = threading.Thread(target=self._drain_stderr,
                                            args=(self._proc,), daemon=True)
        self._log_reader.start()
        deadline = time.time() + 20.0
        active_file = os.path.join(self._profile, "DevToolsActivePort")
        while time.time() < deadline:
            try:
                with open(active_file, "r", encoding="ascii", errors="replace") as handle:
                    lines = handle.read().splitlines()
            except OSError:
                lines = []
            if lines and lines[0].strip().isdigit():
                self._port = int(lines[0].strip())
                return
            if self._proc.poll() is not None:
                break
            time.sleep(0.05)
        detail = self._err_text.strip().splitlines()
        self.close()
        hint = (" " + detail[-1]) if detail else ""
        raise RenderError("Chrome did not start in time.%s" % hint)

    def _drain_stderr(self, proc):
        """Keep the last Chrome messages, and stop the pipe from filling."""
        stream = proc.stderr
        if stream is None:
            return
        try:
            for line in iter(stream.readline, b""):
                text = line.decode("utf-8", "replace")
                self._err_text = (self._err_text + text)[-4000:]
        except (OSError, ValueError):
            pass

    def _new_tab(self):
        url = "http://127.0.0.1:%d/json/new?about:blank" % self._port
        last_error = None
        for method in ("PUT", "GET"):
            try:
                request = Request(url, method=method)
                with urlopen(request, timeout=15) as response:
                    data = json.loads(response.read().decode("utf-8", "replace"))
            except Exception as exc:  # older and newer Chrome differ here
                last_error = exc
                continue
            ws_url = data.get("webSocketDebuggerUrl") if isinstance(data, dict) else ""
            if isinstance(ws_url, str) and ws_url:
                return ws_url
        raise RenderError("Cannot open a Chrome tab: %s" % (last_error or "unknown error"))

    def _enable_blocker(self):
        try:
            self._session.call("Fetch.enable", {
                "patterns": [{"urlPattern": "*", "requestStage": "Request"}],
            })
            self._blocker = True
        except RenderError:
            self._blocker = False
            self.on_log("warn", "Chrome cannot stop form posts in this version. "
                                "The page scripts can send them.")

    def render(self, url, should_stop=None, hash_route=""):
        """Open a page, wait for it, and return its HTML and its files.

        ``hash_route`` opens a fresh document at that route. A fresh load
        is needed because a router can read ``location.hash`` only at load.
        The blank page makes Chrome replace the document before the route.
        """
        with self._lock:
            if self._closed:
                raise RenderError("The browser was closed.")
            self._ensure_started()
            session = self._session
            target_url = _hash_target(url, hash_route) if hash_route else url
            state = {
                "inflight": set(),
                "responses": {},
                "loaded": False,
                "blank_loaded": False,
                "phase": "target",
                "last": time.time(),
                "blocked": 0,
            }

            def on_event(message):
                method = message.get("method")
                params = message.get("params") or {}
                if method == "Network.requestWillBeSent":
                    request_id = params.get("requestId")
                    if request_id:
                        state["inflight"].add(request_id)
                        state["responses"].pop(request_id, None)
                        state["last"] = time.time()
                elif method in ("Network.loadingFinished", "Network.loadingFailed"):
                    state["inflight"].discard(params.get("requestId"))
                    state["last"] = time.time()
                elif method == "Network.responseReceived":
                    request_id = params.get("requestId")
                    response = params.get("response") or {}
                    if request_id and not response.get("fromDiskCache"):
                        state["responses"][request_id] = {
                            "url": response.get("url") or "",
                            "mime": response.get("mimeType") or "",
                            "status": response.get("status"),
                            "length": response.get("encodedDataLength") or 0,
                        }
                    state["last"] = time.time()
                elif method == "Page.loadEventFired":
                    if state.get("phase") == "blank":
                        state["blank_loaded"] = True
                    else:
                        state["loaded"] = True
                        # Always give the page the full quiet time after load,
                        # so a fetch that starts in a timer is not missed.
                        state["last"] = time.time()

            def on_pause(params):
                request_id = params.get("requestId")
                if not request_id:
                    return
                method = ((params.get("request") or {}).get("method") or "GET").upper()
                if not self._blocker or method in _SAFE_METHODS:
                    session.send_nowait("Fetch.continueRequest",
                                        {"requestId": request_id})
                else:
                    # An empty reply stops the change. A 204 also keeps the
                    # current page in place when a form sends itself.
                    session.send_nowait("Fetch.fulfillRequest", {
                        "requestId": request_id,
                        "responseCode": 204,
                        "responseHeaders": [],
                        "body": "",
                    })
                    state["blocked"] += 1

            session.handler = on_event
            session.pause_handler = on_pause
            try:
                if hash_route:
                    state["phase"] = "blank"
                    session.call("Page.navigate", {"url": "about:blank"}, timeout=10)
                    blank_deadline = time.time() + 3.0
                    while (not state["blank_loaded"]
                           and time.time() < blank_deadline
                           and not (should_stop is not None and should_stop())):
                        session.pump(0.05)
                    state["inflight"].clear()
                    state["responses"].clear()
                    state["loaded"] = False
                    state["blank_loaded"] = False
                    state["phase"] = "target"
                    state["last"] = time.time()
                try:
                    result = session.call("Page.navigate", {"url": target_url},
                                          timeout=30)
                except TimeoutError:
                    raise RenderError("Chrome did not answer in time.")
                if result.get("errorText"):
                    raise NavigateError(str(result["errorText"]))
                deadline = time.time() + self.timeout
                while time.time() < deadline:
                    if should_stop is not None and should_stop():
                        break
                    session.pump(min(0.25, max(0.01, deadline - time.time())))
                    if state["loaded"] and not state["inflight"]:
                        if time.time() - state["last"] >= self.idle:
                            break
                if (self.scroll and time.time() < deadline
                        and not (should_stop is not None and should_stop())):
                    scroll_done = self._scroll_page(session, state, should_stop,
                                                    deadline)
                    if (not scroll_done and time.time() >= deadline
                            and not (should_stop is not None and should_stop())):
                        self.on_log("warn", "Scrolling stopped at the render timeout. "
                                            "The saved page may miss content that "
                                            "loads on scroll.")
                html, final_url = self._dom(session, target_url)
                resources = self._bodies(session, state)
            finally:
                session.handler = None
                session.pause_handler = None
            if state["loaded"] is False and not html.strip():
                raise RenderError("Chrome did not load the page.")
            if state["blocked"]:
                self.on_log("warn", "Stopped %d form post%s that page scripts tried "
                                    "to send." % (state["blocked"],
                                                  "" if state["blocked"] == 1 else "s"))
            return Rendered(html, final_url, resources)

    def _runtime_value(self, session, expression, timeout=10):
        result = session.call("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": True,
        }, timeout=timeout)
        if result.get("exceptionDetails"):
            return None
        return (result.get("result") or {}).get("value")

    def _scroll_metrics(self, session):
        value = self._runtime_value(session, _SCROLL_METRICS_EXPRESSION)
        if not isinstance(value, dict):
            return None
        try:
            y = float(value.get("y") or 0)
            view = float(value.get("view") or 0)
            total = float(value.get("total") or 0)
        except (TypeError, ValueError):
            return None
        return y, view, total

    def _wait_quiet(self, session, state, deadline, should_stop, minimum=0.0,
                    quiet_from=0.0):
        started = time.time()
        while time.time() < deadline:
            if should_stop is not None and should_stop():
                return False
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            session.pump(min(0.25, max(0.01, remaining)))
            if state["inflight"]:
                continue
            now = time.time()
            if now - started < minimum:
                continue
            if now - max(state["last"], quiet_from) >= self.idle:
                return True
        return False

    def _scroll_page(self, session, state, should_stop, deadline):
        """Scroll down a page to load content that appears on scroll.

        Each step waits for network activity to stop. At the bottom, a
        full quiet wait catches late loaders before the page is saved.
        Returns True when scrolling reaches the end of the page.
        """
        if self._runtime_value(session, "window.scrollTo(0, 0); true") is None:
            return True
        while time.time() < deadline:
            if should_stop is not None and should_stop():
                return False
            metrics = self._scroll_metrics(session)
            if metrics is None:
                return True
            y, view, total = metrics
            max_y = max(0.0, total - view)
            if max_y <= 2:
                return True
            if y >= max_y - 2:
                if not self._wait_quiet(session, state, deadline, should_stop,
                                        quiet_from=time.time()):
                    return False
                after = self._scroll_metrics(session)
                if after is None:
                    return True
                after_y, after_view, after_total = after
                if after_y + after_view < after_total - 2:
                    continue
                return True
            step = max(_SCROLL_MIN_STEP_PX, view * _SCROLL_VIEWPORT_FRACTION)
            target = min(max_y, y + step)
            expression = "window.scrollTo(0, %d); true" % int(target)
            if self._runtime_value(session, expression) is None:
                return True
            if not self._wait_quiet(session, state, deadline, should_stop,
                                    _SCROLL_SETTLE_SECONDS):
                return False
            after = self._scroll_metrics(session)
            if after is None:
                return True
            after_y, _, after_total = after
            if after_y <= y + 1 and after_total <= total + 1:
                return True
        return False

    def _dom(self, session, url):
        result = session.call("Runtime.evaluate", {
            "expression": _DOM_EXPRESSION,
            "returnByValue": True,
        }, timeout=20)
        if result.get("exceptionDetails"):
            raise RenderError("Chrome cannot read the page text.")
        html = (result.get("result") or {}).get("value")
        if not isinstance(html, str):
            html = ""
        final_url = url
        try:
            info = session.call("Runtime.evaluate", {
                "expression": "location.href",
                "returnByValue": True,
            }, timeout=10)
            value = (info.get("result") or {}).get("value")
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                final_url = value
        except RenderError:
            pass
        return html, final_url

    def _bodies(self, session, state):
        resources = []
        for request_id, info in state["responses"].items():
            raw_url = info["url"]
            if not raw_url or raw_url.startswith(("data:", "blob:", "about:")):
                continue
            status = info["status"]
            if not isinstance(status, int) or not (200 <= status < 300):
                continue
            length = info["length"]
            if isinstance(length, int) and length > self.max_bytes:
                continue
            try:
                reply = session.call("Network.getResponseBody",
                                     {"requestId": request_id}, timeout=20)
            except RenderError:
                continue
            body = reply.get("body") or ""
            try:
                if reply.get("base64Encoded"):
                    data = base64.b64decode(body)
                else:
                    data = body.encode("utf-8", "replace")
            except (ValueError, TypeError):
                continue
            if not data or len(data) > self.max_bytes:
                continue
            resources.append({"url": raw_url, "mime": info["mime"], "data": data})
        return resources

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._ws is not None:
                self._ws.close()
                self._ws = None
            self._session = None
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        proc.kill()
                        proc.wait(timeout=5)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            self._cleanup_profile()

    def _cleanup_profile(self):
        if self._profile:
            shutil.rmtree(self._profile, ignore_errors=True)
            self._profile = ""

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
