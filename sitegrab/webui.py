"""The local web interface: a small page in the browser, no cloud."""

from __future__ import annotations

import html as htmlmod
import json
import os
import re
import secrets
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

from . import (__app_name__, __version__, ai, changes, code_runner, preferences,
               render, servers, webui_report)
from .webui_assets import PAGE
from .webui_fields import (number as _number, patterns as _patterns,
                           selected_pages as _selected_pages)
from .webui_servers import ServerActions
from .webui_sites import SavedSiteActions
from .engine import (Crawler, Options, missing_message, normalize_url,
                     skip_report)
from .openers import open_url
from .serve import start_viewer, stop_viewer

MAX_BODY = 1_000_000
QUEUE_NAME = ".sitegrab-queue.json"


def _body_length(value):
    """Read a Content-Length header safely. None means a bad value."""
    try:
        length = int(value or 0)
    except (TypeError, ValueError):
        return None
    if length < 0:
        return None
    return length


def _float(value, low, high, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _applescript(value):
    """A quoted AppleScript string."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


class App(SavedSiteActions, ServerActions):
    def __init__(self, out_root, prefill="", settings_path=None, default_out_root=None):
        self.out_root = os.path.abspath(os.path.expanduser(out_root))
        self.default_out_root = os.path.abspath(os.path.expanduser(default_out_root or out_root))
        os.makedirs(self.out_root, exist_ok=True)
        self.prefill = prefill or ""
        self.settings_path = os.path.abspath(os.path.expanduser(
            settings_path or preferences.SETTINGS_PATH))
        self.preferences = preferences.load(self.settings_path)
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.crawler = None
        self.thread = None
        self.running = False
        self.stopping = False
        self.url = ""
        self.counts = {"pages": 0, "files": 0, "bytes": 0, "errors": 0}
        self.log = []
        self.seq = 0
        self.result = None
        self.error = None
        self.discovery = None
        self.action = "download"
        self.started = None
        self.finished = None
        self.quitting = False
        self.viewers = {}
        self.servers = servers.ServerManager()
        self.render_note = ""
        self.queue = []
        self.next_queue_id = 1
        self.paused = None
        self.pausing = False
        self._current_payload = {}
        self._current_record = None
        self._load_queue()

    # ---- job control -------------------------------------------------

    def _job_parts(self, payload):
        url = normalize_url(str(payload.get("url") or ""))
        agent = str(payload.get("user_agent") or "").strip()
        render_js = bool(payload.get("render_js", True))
        render_scroll = bool(payload.get("render_scroll", False))
        self.render_note = ""
        if render_js:
            chrome_path = str(self.preferences.get("chrome_path") or "").strip()
            try:
                browser = render.find_browser(chrome_path)
            except Exception:
                browser = ""
            if not browser:
                render_js = False
                render_scroll = False
                self.render_note = (
                    "Chrome was not found at the saved Chrome location. "
                    "Check App settings; the download will use basic mode."
                    if chrome_path else
                    "Chrome is unavailable; the download will use basic mode.")
        else:
            render_scroll = False
        options = Options(
            out_root=self.out_root,
            depth=_number(payload.get("depth"), 0, 30, 5),
            max_pages=_number(payload.get("pages"), 1, 200000, 500),
            threads=_number(payload.get("threads"), 1, 8, 8),
            delay=_float(payload.get("wait"), 0.0, 30.0, 0.0),
            external=bool(payload.get("external")),
            overwrite=bool(payload.get("overwrite")),
            robots=not bool(payload.get("ignore_robots")),
            sitemap=bool(payload.get("sitemap", True)),
            include=_patterns(payload.get("include")),
            exclude=_patterns(payload.get("exclude")),
            render_js=render_js,
            render_scroll=render_js and render_scroll,
            interactive=bool(payload.get("interactive")),
            cookies_file=str(payload.get("cookies") or "").strip(),
        )
        if agent:
            options.user_agent = agent
        return url, options

    def _queue_path(self):
        return os.path.join(self.out_root, QUEUE_NAME)

    def _load_queue(self):
        try:
            with open(self._queue_path(), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        raw_queue = data.get("queue")
        if isinstance(raw_queue, list):
            for raw in raw_queue[:500]:
                if not isinstance(raw, dict):
                    continue
                payload = raw.get("payload")
                if not isinstance(payload, dict):
                    continue
                try:
                    url = normalize_url(str(raw.get("url") or payload.get("url") or ""))
                except ValueError:
                    continue
                saved = dict(payload)
                saved["url"] = url
                try:
                    qid = int(raw.get("id") or 0)
                except (TypeError, ValueError):
                    qid = 0
                if qid < 1 or any(entry["id"] == qid for entry in self.queue):
                    qid = self.next_queue_id
                self.next_queue_id = max(self.next_queue_id, qid + 1)
                self.queue.append({"id": qid, "url": url, "payload": saved,
                                   "action": "download"})
        record = data.get("paused")
        if not isinstance(record, dict):
            record = data.get("current")
        if isinstance(record, dict):
            payload = record.get("payload")
            if isinstance(payload, dict):
                try:
                    url = normalize_url(str(record.get("url") or payload.get("url") or ""))
                except ValueError:
                    url = ""
                if url:
                    saved = dict(payload)
                    saved["url"] = url
                    counts = record.get("counts")
                    if not isinstance(counts, dict):
                        counts = {}
                    clean_counts = {}
                    for key in ("pages", "files", "bytes", "errors"):
                        try:
                            clean_counts[key] = max(0, int(counts.get(key) or 0))
                        except (TypeError, ValueError):
                            clean_counts[key] = 0
                    result = record.get("result")
                    if not isinstance(result, dict):
                        result = None
                    self.paused = {
                        "url": url, "payload": saved, "action": "download",
                        "counts": clean_counts, "result": result,
                        "started": record.get("started"),
                        "finished": record.get("finished"),
                    }
                    self.url = url
                    self.counts = clean_counts
                    self.result = result
                    self.action = "download"
                    self.started = record.get("started")
                    self.finished = record.get("finished")
                    self.add_log("info", "Found a paused download. Press Resume to continue.")

    def _save_queue(self):
        with self.lock:
            data = {
                "version": 1,
                "queue": [{"id": entry["id"], "url": entry["url"],
                           "payload": entry["payload"],
                           "action": entry.get("action", "download")}
                          for entry in self.queue],
                "paused": self.paused,
                "current": self._current_record if self.running else None,
            }
            path = self._queue_path()
            temporary = path + ".part"
            try:
                with open(temporary, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, indent=1)
                os.replace(temporary, path)
            except (OSError, TypeError, ValueError):
                try:
                    if os.path.exists(temporary):
                        os.remove(temporary)
                except OSError:
                    pass

    def _queue_summary(self):
        with self.lock:
            return [{"id": entry["id"], "url": entry["url"]}
                    for entry in self.queue]

    def _begin_job(self, url, options, action, payload=None):
        saved_payload = dict(payload or {})
        saved_payload["url"] = url
        self.crawler = Crawler(url, options, on_event=self.on_event)
        self.log = []
        self.seq = 0
        self.counts = {"pages": 0, "files": 0, "bytes": 0, "errors": 0}
        self.result = None
        self.error = None
        self.discovery = None
        self.url = url
        self.started = time.time()
        self.finished = None
        self.running = True
        self.stopping = False
        self.pausing = False
        self.paused = None
        self.action = action
        self._current_payload = saved_payload
        self._current_record = {"url": url, "payload": saved_payload,
                                "action": action}
        self._save_queue()
        self.thread = threading.Thread(target=self._run, name="sitegrab-job", daemon=True)
        self.thread.start()

    def start_job(self, payload):
        with self.lock:
            if self.running:
                raise ValueError("A download is already running.")
            if self.paused is not None:
                raise ValueError("A download is paused. Resume or stop it first.")
            url, options = self._job_parts(payload)
            options.pick_pages = _selected_pages(payload, url)
            self._begin_job(url, options, "download", payload=payload)
        return {"ok": True}

    def start_discover(self, payload):
        with self.lock:
            if self.running:
                raise ValueError("A download is already running.")
            if self.paused is not None:
                raise ValueError("A download is paused. Resume or stop it first.")
            url, options = self._job_parts(payload)
            options.pick_pages = ()
            self._begin_job(url, options, "discover", payload=payload)
        return {"ok": True}

    def _start_next_queued_locked(self):
        while (self.queue and not self.running and self.paused is None
               and not self.quitting):
            entry = self.queue[0]
            payload = dict(entry.get("payload") or {})
            payload["url"] = entry.get("url") or payload.get("url") or ""
            action = entry.get("action") or "download"
            try:
                url, options = self._job_parts(payload)
                options.pick_pages = (_selected_pages(payload, url)
                                      if action == "download" else ())
            except Exception as exc:
                self.add_log("error", "Could not start queued %s: %s"
                             % (entry.get("url") or "address", exc))
                return False
            self.queue.pop(0)
            try:
                self._begin_job(url, options, action, payload=payload)
            except Exception as exc:
                self.queue.insert(0, entry)
                self.add_log("error", "Could not start queued %s: %s"
                             % (entry.get("url") or "address", exc))
                return False
            return True
        return False

    def _start_next_queued(self):
        with self.lock:
            return self._start_next_queued_locked()

    def add_to_queue(self, payload):
        with self.lock:
            if self.quitting:
                raise ValueError("SiteGrab is closing.")
            url = normalize_url(str(payload.get("url") or ""))
            for pattern in _patterns(payload.get("include")) + _patterns(payload.get("exclude")):
                re.compile(pattern)
            saved = dict(payload)
            saved["url"] = url
            entry = {"id": self.next_queue_id, "url": url, "payload": saved,
                     "action": "download"}
            self.next_queue_id += 1
            self.queue.append(entry)
            started = False
            if not self.running and self.paused is None:
                started = self._start_next_queued_locked()
            self._save_queue()
            return {"ok": True, "id": entry["id"], "url": url, "started": started}

    def remove_queued(self, payload):
        with self.lock:
            try:
                qid = int(payload.get("id"))
            except (TypeError, ValueError):
                raise ValueError("Choose a queued address.")
            for index, entry in enumerate(self.queue):
                if entry.get("id") == qid:
                    del self.queue[index]
                    self._save_queue()
                    return {"ok": True}
            raise ValueError("That address is not in the queue.")

    def clear_queue(self):
        with self.lock:
            self.queue = []
            self._save_queue()
            return {"ok": True}

    def start_queue(self):
        with self.lock:
            if self.running:
                return {"ok": True, "started": False, "url": self.url}
            if self.paused is not None:
                raise ValueError("Resume or stop the paused download first.")
            if not self.queue:
                raise ValueError("The queue is empty.")
            started = self._start_next_queued_locked()
            if not started:
                raise ValueError("Could not start a queued address.")
            return {"ok": True, "started": True, "url": self.url}

    def pause_job(self):
        with self.lock:
            if not self.running:
                if self.paused is not None:
                    return {"ok": True, "paused": True}
                raise ValueError("There is no download to pause.")
            if self.action != "download":
                raise ValueError("Pause works only while a download runs.")
            if self.stopping:
                raise ValueError("The download is stopping.")
            if self.pausing:
                return {"ok": True}
            self.pausing = True
            crawler = self.crawler
        if crawler is not None:
            crawler.stop()
        return {"ok": True}

    def resume_job(self):
        with self.lock:
            if self.running:
                raise ValueError("A download is already running.")
            if self.paused is None:
                raise ValueError("There is no paused download to resume.")
            record = self.paused
            payload = dict(record.get("payload") or {})
            payload["url"] = record.get("url") or payload.get("url") or ""
            action = record.get("action") or "download"
            try:
                url, options = self._job_parts(payload)
                options.pick_pages = (_selected_pages(payload, url)
                                      if action == "download" else ())
                self.paused = None
                self._begin_job(url, options, action, payload=payload)
            except Exception:
                self.paused = record
                self._save_queue()
                raise
            return {"ok": True, "url": url}

    def _run(self):
        crawler = self.crawler
        action = self.action
        try:
            if self.render_note:
                self.add_log("warn", self.render_note)
            if action == "discover":
                found = crawler.discover_pages()
                if isinstance(found, dict) and self.render_note:
                    note = str(found.get("note") or "").strip()
                    found["note"] = ((note + " ") if note else "") + self.render_note
                with self.lock:
                    self.discovery = found
            else:
                if action == "download":
                    try:
                        changes.ensure_baseline(crawler.site_dir,
                                                url=crawler.start_url)
                    except Exception as exc:
                        self.add_log("warn", "Could not save the first text snapshot: %s"
                                     % exc)
                result = crawler.run()
                data = result.to_dict()
                if action == "download" and not result.stopped:
                    try:
                        captured = changes.capture_site(result.site_dir,
                                                        url=crawler.start_url)
                        if captured.get("report") is not None:
                            data["change_report"] = changes.brief_report(captured["report"])
                            summary = captured["report"].get("summary") or {}
                            self.add_log(
                                "info",
                                "Change report: %d added, %d removed, %d changed."
                                % (int(summary.get("added") or 0),
                                   int(summary.get("removed") or 0),
                                   int(summary.get("changed") or 0)))
                        elif not captured.get("enabled"):
                            data["change_report"] = {"available": False,
                                                      "enabled": False}
                        elif captured.get("saved"):
                            data["change_report"] = {
                                "available": False,
                                "snapshot": captured.get("snapshot") or {},
                            }
                        else:
                            data["change_report"] = {"available": False}
                    except Exception as exc:
                        self.add_log("warn", "Could not save the text snapshot: %s" % exc)
                        data["change_report"] = {"available": False,
                                                  "error": str(exc)}
                with self.lock:
                    self.result = data
                report = skip_report(result.skip_reasons)
                if result.already_saved:
                    self.add_log("info", "Up to date: %d files checked, none changed. %s"
                                 % (result.unchanged, report))
                else:
                    self.add_log("info", "Finished: %d pages, %d files, %s. %s"
                                 % (result.pages, result.files, _size(result.bytes),
                                    report))
                mode_label = (self.result or {}).get("render_mode_label")
                if mode_label:
                    self.add_log("info", "Mode used: %s." % mode_label)
                if result.missing:
                    self.add_log("warn", missing_message(result.missing))
        except Exception as exc:
            with self.lock:
                self.error = str(exc)
            if action == "discover":
                self.add_log("error", "Could not find pages: %s" % exc)
            else:
                self.add_log("error", "The download failed: %s" % exc)
        finally:
            should_start = False
            with self.lock:
                paused_this_run = (self.pausing and action == "download"
                                   and isinstance(self.result, dict)
                                   and bool(self.result.get("stopped")))
                keep_for_quit = (self.quitting and action == "download"
                                 and self._current_record is not None
                                 and (self.result is None
                                      or (isinstance(self.result, dict)
                                          and self.result.get("stopped"))))
                if paused_this_run or keep_for_quit:
                    self.paused = {
                        "url": self.url,
                        "payload": dict(self._current_payload),
                        "action": "download",
                        "counts": dict(self.counts),
                        "result": self.result,
                        "started": self.started,
                        "finished": time.time(),
                    }
                    self._current_record = None
                    self.add_log("info", "Paused. Press Resume to continue.")
                else:
                    self._current_record = None
                self.running = False
                self.stopping = False
                self.pausing = False
                self.finished = time.time()
                self.crawler = None
                self._save_queue()
                should_start = (not paused_this_run and not keep_for_quit
                                and not self.quitting and action == "download")
            if should_start:
                self._start_next_queued()

    def stop_job(self):
        with self.lock:
            if self.paused is not None and not self.running:
                if self.quitting:
                    return {"ok": True}
                self.paused = None
                self._save_queue()
                self._start_next_queued_locked()
                return {"ok": True}
            crawler = self.crawler
            if not self.running:
                return {"ok": True}
            self.stopping = True
            self.pausing = False
            if not self.quitting:
                self._current_record = None
                self._save_queue()
        if crawler is not None:
            crawler.stop()
        return {"ok": True}

    def cancel_discover(self):
        with self.lock:
            if self.running:
                return {"ok": True}
            self.discovery = None
            if self.action == "discover":
                self.action = "download"
            started = False
            if self.paused is None and self.queue:
                started = self._start_next_queued_locked()
        return {"ok": True, "started": started}

    def on_event(self, event):
        kind = event.get("type")
        if kind == "log":
            self.add_log(event.get("level", "info"), event.get("message", ""))
        elif kind == "progress":
            with self.lock:
                self.counts = {
                    "pages": event.get("pages", 0),
                    "files": event.get("files", 0),
                    "bytes": event.get("bytes", 0),
                    "errors": event.get("errors", 0),
                }
        elif kind == "done":
            with self.lock:
                self.result = event.get("result")

    def add_log(self, level, message):
        with self.lock:
            self.seq += 1
            self.log.append({
                "seq": self.seq,
                "level": level,
                "message": message,
                "time": time.strftime("%H:%M:%S"),
            })
            if len(self.log) > 800:
                del self.log[:-800]

    # ---- data for the page -------------------------------------------

    def status(self):
        with self.lock:
            return {
                "running": self.running,
                "stopping": self.stopping,
                "pausing": self.pausing,
                "paused": self.paused is not None,
                "paused_url": ((self.paused.get("url") or "")
                               if self.paused else ""),
                "queue": self._queue_summary(),
                "url": self.url,
                "counts": dict(self.counts),
                "log": list(self.log[-400:]),
                "result": self.result,
                "error": self.error,
                "action": self.action,
                "started": self.started,
                "finished": self.finished,
                "discovery": self.discovery,
                "out_root": self.out_root,
            }

    def get_preferences(self):
        self.preferences = preferences.load(self.settings_path)
        data = dict(self.preferences)
        return {"preferences": data, "folder": self.out_root,
                "default_folder": self.default_out_root}

    def _set_out_root(self, folder):
        folder = os.path.abspath(os.path.expanduser(folder))
        os.makedirs(folder, exist_ok=True)
        with self.lock:
            old_queue = os.path.abspath(self._queue_path())
            self.out_root = folder
            self._save_queue()
            if os.path.abspath(self._queue_path()) != old_queue:
                try:
                    os.remove(old_queue)
                except OSError:
                    pass

    def save_preferences(self, payload):
        if payload.get("reset"):
            saved = preferences.reset(self.settings_path)
            self._set_out_root(self.default_out_root)
            self.preferences = saved
            return self.get_preferences()
        values = payload.get("preferences")
        if not isinstance(values, dict):
            values = payload
        saved = preferences.save(values, self.settings_path)
        self.preferences = saved
        folder = str(saved.get("default_folder") or "").strip()
        if folder and os.path.isdir(folder):
            self._set_out_root(folder)
        return self.get_preferences()

    def _choose_path(self, prompt):
        script = 'POSIX path of (choose folder with prompt %s)' % _applescript(prompt)
        try:
            completed = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, text=True, timeout=300,
            )
        except (OSError, subprocess.SubprocessError):
            raise ValueError("Could not open the folder picker.")
        folder = (completed.stdout or "").strip()
        if completed.returncode != 0 or not folder:
            return ""
        folder = os.path.abspath(os.path.expanduser(folder))
        return folder if os.path.isdir(folder) else ""

    def choose_folder(self):
        folder = self._choose_path("Choose a folder for saved websites")
        if not folder:
            return {"path": None}
        self._set_out_root(folder)
        try:
            self.preferences = preferences.save({"default_folder": folder},
                                                self.settings_path)
        except ValueError:
            self.preferences = preferences.load(self.settings_path)
        return {"path": self.out_root}

    # ---- optional AI -------------------------------------------------

    def ai_settings(self):
        settings = ai.load_settings()
        settings["key_set"] = ai.key_available()
        return {"settings": settings}

    def save_ai_settings(self, payload):
        if payload.get("forget_key"):
            ai.delete_key()
        key = str(payload.get("key") or "").strip()
        if key:
            ai.set_key(key)
        settings = ai.save_settings(payload)
        settings["key_set"] = ai.key_available()
        return {"settings": settings}

    def ai_fill(self, payload):
        fields = payload.get("fields")
        if not isinstance(fields, dict):
            fields = {}
        safe = {key: fields.get(key, "") for key in (
            "name", "template", "mode", "folder", "port", "start",
            "spa", "read_only", "target")}
        return ai.fill(str(payload.get("template") or ""), safe,
                       str(payload.get("prompt") or ""))

    def _open_viewer(self, site_dir, start_file="", relay=False):
        site_dir = os.path.realpath(os.path.expanduser(site_dir))
        if not site_dir or not os.path.isdir(site_dir):
            raise ValueError("That saved site is no longer on disk.")
        if not self._path_allowed(site_dir):
            raise ValueError("That folder is outside the download folder.")
        key = (site_dir, bool(relay))
        with self.lock:
            viewer = self.viewers.get(key)
        if viewer is None:
            try:
                server, port = start_viewer(site_dir, relay=relay)
            except ValueError as exc:
                raise ValueError(str(exc))
            viewer = self._install_viewer(key, server, port)
        port = viewer[1]
        rel = ""
        if start_file:
            start = os.path.realpath(os.path.expanduser(start_file))
            if self._path_allowed(start) and os.path.isfile(start):
                try:
                    candidate = os.path.relpath(start, site_dir)
                except ValueError:
                    candidate = ""
                if candidate and not candidate.startswith(".."):
                    rel = candidate.replace(os.sep, "/")
        if not rel:
            for name in ("index.html", "index.htm"):
                if os.path.isfile(os.path.join(site_dir, name)):
                    rel = name
                    break
        url = "http://127.0.0.1:%d/" % port
        if rel:
            url += quote(rel, safe="/")
        if not open_url(url):
            raise ValueError("Could not open the browser.")
        return {"ok": True, "url": url}

    def _install_viewer(self, key, server, port):
        """Keep the first viewer when two requests race to open one site."""
        with self.lock:
            viewer = self.viewers.setdefault(key, (server, port))
        if viewer[0] is not server:
            stop_viewer(server)
        return viewer

    def close_viewers(self):
        self.servers.stop_all()
        with self.lock:
            viewers = list(self.viewers.values())
            self.viewers.clear()
        for server, _ in viewers:
            stop_viewer(server)

    # ---- the page -----------------------------------------------------

    def page(self):
        return (PAGE
                .replace("{{token}}", _js(self.token))
                .replace("{{out}}", htmlmod.escape(self.out_root))
                .replace("{{prefill}}", _js(self.prefill))
                .replace("{{code_note}}", htmlmod.escape(code_runner.limits_note()))
                .replace("{{version}}", __version__)
                .replace("{{app}}", __app_name__))


def _js(value):
    """A JSON string that is safe inside a script element."""
    return (json.dumps(value)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026"))


def _size(value):
    from .engine import human_size
    return human_size(value)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "SiteGrab"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        def _host_ok(self):
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            return host in ("127.0.0.1", "localhost")

        def _send(self, code, content_type, body):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

        def _json(self, payload, code=200):
            body = json.dumps(payload).encode("utf-8")
            self._send(code, "application/json; charset=utf-8", body)

        def _token_ok(self):
            given = self.headers.get("X-SiteGrab") or ""
            return secrets.compare_digest(given, app.token)

        def _reject(self, code, message):
            self._json({"error": message}, code)

        def _send_report(self):
            query = parse_qs(urlsplit(self.path).query)
            key = (query.get("key") or [""])[0] or self.headers.get("X-SiteGrab") or ""
            if not secrets.compare_digest(key, app.token):
                self._reject(403, "This page is not allowed. Reload the SiteGrab page.")
                return
            site = str((query.get("site") or [""])[0] or "").strip()
            from_id = str((query.get("from") or [""])[0] or "").strip()
            to_id = str((query.get("to") or [""])[0] or "").strip()
            theme = str((query.get("theme") or ["system"])[0] or "system").lower()
            if theme not in ("light", "dark"):
                theme = "system"
            try:
                report = app.snapshot_report({
                    "name": site, "from": from_id, "to": to_id,
                }).get("report") or {}
                body = webui_report.page(site, report, theme=theme).encode("utf-8")
                self._send(200, "text/html; charset=utf-8", body)
            except (ValueError, re.error) as exc:
                body = webui_report.page(site, None, error=str(exc),
                                         theme=theme).encode("utf-8")
                self._send(400, "text/html; charset=utf-8", body)
            except Exception as exc:
                body = webui_report.page(
                    site, None, error="SiteGrab could not build this report: %s" % exc,
                    theme=theme).encode("utf-8")
                self._send(500, "text/html; charset=utf-8", body)

        def do_GET(self):
            if not self._host_ok():
                self._reject(403, "Bad host header.")
                return
            path = urlsplit(self.path).path
            if path in ("/", "/index.html"):
                body = app.page().encode("utf-8")
                self._send(200, "text/html; charset=utf-8", body)
                return
            if path == "/favicon.ico":
                self._send(204, "image/x-icon", b"")
                return
            if path == "/report":
                self._send_report()
                return
            if not self._token_ok():
                self._reject(403, "This page is not allowed. Reload the SiteGrab page.")
                return
            if path == "/api/status":
                self._json(app.status())
            elif path == "/api/recent":
                self._json(app.recent())
            elif path == "/api/preferences":
                self._json(app.get_preferences())
            elif path == "/api/servers":
                self._json(app.servers_status())
            elif path == "/api/ai/settings":
                self._json(app.ai_settings())
            else:
                self._reject(404, "Not found.")

        def do_POST(self):
            if not self._host_ok():
                self._reject(403, "Bad host header.")
                return
            if not self._token_ok():
                self._reject(403, "This page is not allowed. Reload the SiteGrab page.")
                return
            length = _body_length(self.headers.get("Content-Length"))
            if length is None:
                self._reject(400, "Bad Content-Length.")
                return
            if length > MAX_BODY:
                self._reject(413, "Request too large.")
                return
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8", "replace") or "{}")
            except ValueError:
                self._reject(400, "Bad JSON.")
                return
            if not isinstance(payload, dict):
                self._reject(400, "Bad request.")
                return
            path = urlsplit(self.path).path
            try:
                if path == "/api/start":
                    self._json(app.start_job(payload))
                elif path == "/api/discover":
                    self._json(app.start_discover(payload))
                elif path == "/api/discover/cancel":
                    self._json(app.cancel_discover())
                elif path == "/api/stop":
                    self._json(app.stop_job())
                elif path == "/api/pause":
                    self._json(app.pause_job())
                elif path == "/api/resume":
                    self._json(app.resume_job())
                elif path == "/api/queue/add":
                    self._json(app.add_to_queue(payload))
                elif path == "/api/queue/remove":
                    self._json(app.remove_queued(payload))
                elif path == "/api/queue/clear":
                    self._json(app.clear_queue())
                elif path == "/api/queue/start":
                    self._json(app.start_queue())
                elif path == "/api/open":
                    self._json(app.open_target(payload))
                elif path == "/api/recent/delete":
                    self._json(app.delete_site(payload))
                elif path == "/api/recent/search":
                    self._json(app.search_library(payload))
                elif path == "/api/recent/rebuild-index":
                    self._json(app.rebuild_library_index(payload))
                elif path == "/api/recent/open":
                    self._json(app.open_library_page(payload))
                elif path == "/api/recent/connection":
                    self._json(app.set_site_connection(payload))
                elif path == "/api/recent/start":
                    self._json(app.set_site_start(payload))
                elif path == "/api/recent/stop-viewer":
                    self._json(app.stop_site_viewer(payload))
                elif path == "/api/recent/update-settings":
                    self._json(app.save_site_update(payload))
                elif path == "/api/recent/update":
                    self._json(app.update_site(payload))
                elif path == "/api/recent/snapshots/compare":
                    self._json(app.snapshot_report(payload))
                elif path == "/api/recent/snapshots/toggle":
                    self._json(app.toggle_site_snapshots(payload))
                elif path == "/api/recent/snapshots/delete":
                    self._json(app.delete_site_snapshots(payload))
                elif path == "/api/preferences":
                    self._json(app.save_preferences(payload))
                elif path == "/api/folder":
                    self._json(app.choose_folder())
                elif path == "/api/servers/folder":
                    self._json(app.pick_server_folder())
                elif path == "/api/servers/check":
                    self._json(app.check_server_folder(payload))
                elif path == "/api/servers/starter":
                    self._json(app.write_server_starter(payload))
                elif path == "/api/servers/save-live":
                    self._json(app.save_live_copy(payload))
                elif path == "/api/servers/save":
                    self._json(app.save_server(payload))
                elif path == "/api/servers/select":
                    self._json(app.select_site_server(payload))
                elif path == "/api/servers/start":
                    self._json(app.start_server(payload))
                elif path == "/api/servers/stop":
                    self._json(app.stop_server(payload))
                elif path == "/api/servers/delete":
                    self._json(app.delete_server(payload))
                elif path == "/api/servers/open":
                    self._json(app.open_server(payload))
                elif path == "/api/ai/settings":
                    self._json(app.save_ai_settings(payload))
                elif path == "/api/ai/fill":
                    self._json(app.ai_fill(payload))
                elif path == "/api/quit":
                    app.quitting = True
                    self._json({"ok": True})

                    def close():
                        app.close_viewers()
                        self.server.shutdown()

                    threading.Thread(target=close, daemon=True).start()
                else:
                    self._reject(404, "Not found.")
            except (ValueError, re.error) as exc:
                self._reject(400, str(exc))
            except Exception as exc:
                self._reject(500, "Unexpected error: %s" % exc)

    return Handler


def _bind_gui_server(handler, port):
    """Bind the local interface. Port 0 lets the system pick a free port."""
    candidates = [0] if port == 0 else range(port, port + 20)
    for candidate in candidates:
        try:
            return ThreadingHTTPServer(("127.0.0.1", candidate), handler)
        except OSError:
            continue
    return None


def run_gui(out_root, port=8765, open_browser=True, prefill="", use_preferences=True):
    default_root = os.path.abspath(os.path.expanduser(out_root))
    folder = default_root
    if use_preferences:
        try:
            saved = str(preferences.load().get("default_folder") or "").strip()
        except Exception:
            saved = ""
        if saved and os.path.isdir(os.path.expanduser(saved)):
            folder = os.path.abspath(os.path.expanduser(saved))
    app = App(folder, prefill, default_out_root=default_root)
    handler = make_handler(app)
    server = _bind_gui_server(handler, port)
    if server is None:
        print("SiteGrab could not find a free port near %d." % port)
        return 1
    server.daemon_threads = True
    address = "http://127.0.0.1:%d/" % server.server_address[1]
    parent_text = os.environ.get("SITEGRAB_PARENT_PID", "").strip()
    app_mode = os.name == "posix" and parent_text.isdigit()

    print("%s %s" % (__app_name__, __version__), flush=True)
    print("Local interface: %s" % address, flush=True)
    if app_mode:
        print("SITEGRAB_URL=%s" % address, flush=True)
    print("Close this window or press Control-C to stop.", flush=True)

    def request_shutdown(signum, frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    old_sigterm = None
    try:
        old_sigterm = signal.signal(signal.SIGTERM, request_shutdown)
    except (ValueError, OSError, AttributeError):
        old_sigterm = None

    if app_mode:
        parent_pid = int(parent_text)

        def watch_parent():
            while True:
                time.sleep(0.5)
                try:
                    os.kill(parent_pid, 0)
                except ProcessLookupError:
                    break
                except PermissionError:
                    continue
                except OSError:
                    break
            try:
                server.shutdown()
            except OSError:
                pass

        threading.Thread(target=watch_parent, name="sitegrab-parent-watch",
                         daemon=True).start()
    if open_browser:
        open_url(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if old_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, old_sigterm)
            except (ValueError, OSError):
                pass
        app.quitting = True
        app.stop_job()
        app.close_viewers()
        server.server_close()
    print("\nSiteGrab closed.", flush=True)
    return 0
