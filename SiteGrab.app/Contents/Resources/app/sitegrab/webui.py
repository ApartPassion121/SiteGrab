"""The local web interface: a small page in the browser, no cloud."""

from __future__ import annotations

import html as htmlmod
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit

from . import __app_name__, __version__, ai, code_runner, livecopy, paths, preferences, render, servers
from .webui_assets import PAGE
from .engine import (Crawler, Options, clean_url, is_safe_page_url, is_same_host,
                     missing_message, normalize_url, skip_report)
from .openers import open_folder, open_url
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


def _number(value, low, high, default):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _float(value, low, high, default):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _patterns(value):
    if not isinstance(value, str):
        return ()
    parts = [item.strip() for item in re.split(r"[\n,]+", value) if item.strip()]
    return tuple(parts)


def _selected_pages(payload, url):
    """The pages the user picked, or () for a full download."""
    if "selected_pages" not in payload or payload.get("selected_pages") is None:
        return ()
    raw = payload.get("selected_pages")
    if not isinstance(raw, list) or not raw:
        raise ValueError("Pick at least one page.")
    pages = []
    for item in raw[:5000]:
        try:
            page = clean_url(normalize_url(str(item)))
        except ValueError:
            continue
        if (is_same_host(page, url) and is_safe_page_url(page)
                and page not in pages):
            pages.append(page)
    if not pages:
        raise ValueError("Pick at least one page.")
    return tuple(pages)


def _applescript(value):
    """A quoted AppleScript string."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


class App:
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
                result = crawler.run()
                with self.lock:
                    self.result = result.to_dict()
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

    def _site_profile_policy(self, site_dir):
        """The one rule for the server profile that controls a saved site."""
        return _SiteProfilePolicy(site_dir, self.servers)

    def recent(self):
        items = []
        try:
            entries = list(os.scandir(self.out_root))
        except OSError:
            entries = []
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False) or entry.name.startswith("."):
                continue
            if not _is_saved_site(entry.path):
                continue
            try:
                modified = entry.stat().st_mtime
            except OSError:
                modified = 0
            start_file = os.path.join(entry.path, "index.html")
            read_only = False
            marker = _site_marker(entry.path)
            if marker:
                read_only = marker.get("read_only") is True
            policy = self._site_profile_policy(entry.path)
            chosen = policy.chosen
            exact = policy.exact
            ambiguous = policy.ambiguous
            start_rel = _site_start_rel(entry.path, marker, chosen)
            start_file = (os.path.join(entry.path, *start_rel.split("/"))
                          if start_rel else "")
            server_items = [
                {"file": item.get("file") or "",
                 "name": item.get("name") or item.get("file") or "",
                 "running": bool(item.get("running"))}
                for item in self.servers.using_folder(entry.path)
            ]
            connection = _site_connection(entry.path, chosen)
            url = str(marker.get("url") or "").strip()
            try:
                update_values = _site_update_settings(marker.get("update"), url)
            except ValueError:
                update_values = _site_update_settings({}, url)
            real_entry = os.path.realpath(entry.path)
            with self.lock:
                viewer_running = any(
                    os.path.realpath(key[0]) == real_entry
                    for key in self.viewers)
            items.append({
                "name": entry.name,
                "path": entry.path,
                "modified": modified,
                "start_file": start_file,
                "start": start_rel,
                "start_choices": _start_choices(entry.path),
                "read_only": read_only,
                "size": _folder_size(entry.path),
                "url": url,
                "update": update_values,
                "servers": server_items,
                "server_file": (chosen or {}).get("file") or "",
                "server_name": (chosen or {}).get("name") or "",
                "server_ambiguous": ambiguous,
                "server_choices": len(exact),
                "connection": connection,
                "relay": connection == "relay",
                "viewer_running": viewer_running,
            })
        items.sort(key=lambda item: item["modified"], reverse=True)
        return {"sites": items, "out_root": self.out_root}

    def set_site_connection(self, payload):
        site_name = str(payload.get("name") or payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(site_name)
        chosen = self._site_profile_policy(site_dir).require_change("connection")
        value = payload.get("connection")
        if value is None and "relay" in payload and not isinstance(payload.get("relay"), str):
            connection = "relay" if payload.get("relay") else "saved"
        elif isinstance(value, bool):
            connection = "relay" if value else "saved"
        else:
            text = str(value or payload.get("relay") or "").strip().lower()
            aliases = {"saved": "saved", "files": "saved", "off": "saved",
                       "relay": "relay", "live": "relay", "on": "relay"}
            connection = aliases.get(text, "")
            if not connection:
                raise ValueError(
                    "Choose Use saved files or Fill missing files from the live site.")
        if connection == "relay":
            has_target = bool(chosen and str(chosen.get("target") or "").strip())
            has_address = bool(str(_site_marker(site_dir).get("url") or "").strip())
            if not has_target and not has_address:
                raise ValueError(
                    "This saved site has no live address. Use saved files, "
                    "or save the site again to keep its address.")
        # The site marker owns the connection choice. The server profile
        # keeps its saved template, live address and cookies file unchanged.
        wanted = connection == "relay"
        restarted = False
        if chosen is not None and chosen.get("mode") in ("files", "relay"):
            file_name = str(chosen.get("file") or "")
            with self.servers.lock:
                entry = self.servers.running.get(file_name)
            if entry is not None and entry.get("kind") != "open":
                if bool(entry.get("relay")) != wanted:
                    # Restart at once so an open server cannot keep using the
                    # old address or cookies after the choice changes.
                    self.servers.start(file_name, relay=wanted)
                    restarted = True
        stopped_viewer = False
        site_real = os.path.realpath(site_dir)
        with self.lock:
            keys = [key for key in self.viewers
                    if os.path.realpath(key[0]) == site_real
                    and bool(key[1]) != wanted]
            viewers = [self.viewers.pop(key) for key in keys]
        for server, _port in viewers:
            stop_viewer(server)
        stopped_viewer = bool(viewers)
        _set_site_connection(site_dir, connection)
        result = self.servers.status()
        current = _site_connection(site_dir, chosen)
        result["restarted"] = restarted
        result["stopped_viewer"] = stopped_viewer
        result["site"] = {"name": site_name, "connection": current,
                          "relay": current == "relay"}
        return result

    def _recent_site(self, name):
        for item in self.recent().get("sites") or []:
            if item.get("name") == name:
                return item
        return {}

    def set_site_start(self, payload):
        """Choose the page that Open shows for a saved site."""
        name = str(payload.get("name") or "").strip()
        site_dir = self._saved_site_dir(name)
        chosen = self._site_profile_policy(site_dir).require_change("start page")
        rel = _site_file_rel(site_dir, payload.get("start"))
        if not rel:
            raise ValueError("Choose a saved page in this site.")
        if chosen and chosen.get("mode") in ("files", "relay"):
            self.servers.save(servers.profile_values(chosen, start=rel))
        marker = _site_marker(site_dir)
        marker["start"] = rel
        marker["preferred_start"] = rel
        _write_site_marker(site_dir, marker)
        return {"ok": True, "site": self._recent_site(name)}

    def save_site_update(self, payload):
        """Keep the settings used by the next Update for one saved site."""
        name = str(payload.get("name") or payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(name)
        marker = _site_marker(site_dir)
        values = payload.get("update")
        if not isinstance(values, dict):
            values = {key: payload.get(key) for key in (
                "depth", "pages", "render_js", "render_scroll", "include",
                "exclude", "selected_pages") if key in payload}
        url = str(marker.get("url") or "").strip()
        update_values = _site_update_settings(values, url)
        marker["update"] = update_values
        _write_site_marker(site_dir, marker)
        return {"ok": True, "update": update_values,
                "site": self._recent_site(name)}

    def update_site(self, payload):
        """Start or queue an update with the saved next-update settings."""
        name = str(payload.get("name") or payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(name)
        marker = _site_marker(site_dir)
        address = str(payload.get("url") or marker.get("url") or "").strip()
        if not address:
            raise ValueError("This saved site has no original address. "
                             "Save it again to update it.")
        url = normalize_url(address)
        saved = marker.get("update") if isinstance(marker.get("update"), dict) else {}
        merged = _site_update_settings(saved or {}, url)
        for key in ("depth", "pages", "render_js", "render_scroll",
                    "include", "exclude", "selected_pages"):
            if key not in saved and key in payload:
                merged[key] = payload.get(key)
        merged = _site_update_settings(merged, url)
        job = {
            "url": url,
            "depth": merged["depth"],
            "pages": merged["pages"],
            "render_js": merged["render_js"],
            "render_scroll": merged["render_scroll"],
            "include": merged["include"],
            "exclude": merged["exclude"],
        }
        if merged["selected_pages"]:
            job["selected_pages"] = list(merged["selected_pages"])
        data = self.add_to_queue(job)
        data["name"] = name
        data["site_url"] = url
        return data

    def delete_site(self, payload):
        """Delete one saved site folder directly inside the download folder."""
        name = str(payload.get("name") or "").strip()
        if (not name or name in (".", "..") or name.startswith(".")
                or "/" in name or "\\" in name or "\x00" in name):
            raise ValueError("Choose a saved site to delete.")
        with self.lock:
            if self.running:
                raise ValueError("A download is running. Wait for it to finish "
                                 "before you delete a saved site.")
            if self.paused is not None:
                paused_url = str(self.paused.get("url") or "")
                if paused_url and paths.site_key(paused_url) == name:
                    raise ValueError("That saved site is paused. Stop the paused "
                                     "download before you delete it.")
            root = os.path.realpath(self.out_root)
            target = os.path.join(self.out_root, name)
            if os.path.islink(target):
                raise ValueError("That folder is not a saved site.")
            real = os.path.realpath(target)
            if os.path.dirname(real) != root or real == root:
                raise ValueError("That folder is outside the download folder.")
            if not os.path.isdir(real):
                raise ValueError("That saved site is no longer on disk.")
            if not _is_saved_site(real):
                raise ValueError("That folder is not a saved site.")
            using = self.servers.using_folder(real)
            running = [item for item in using if item.get("running")]
            confirmed = payload.get("stop_servers")
            confirmed_files = set()
            if isinstance(confirmed, list):
                confirmed_files = {str(item) for item in confirmed}
            waiting = [item for item in running
                       if str(item.get("file") or "") not in confirmed_files]
            if waiting:
                names = []
                for item in waiting:
                    label = str(item.get("name") or item.get("file") or "").strip()
                    if label and label not in names:
                        names.append(label)
                if len(names) == 1:
                    raise ValueError(
                        "The server \"%s\" is running for this folder. Stop it "
                        "first, or confirm that it stops. Its server file stays "
                        "saved." % names[0])
                raise ValueError(
                    "These servers are running for this folder: %s. Stop them "
                    "first, or confirm that they stop. Their server files stay "
                    "saved." % ", ".join("\"%s\"" % label for label in names))
            stopped = []
            for item in running:
                file_name = str(item.get("file") or "")
                if not file_name:
                    continue
                self.servers.stop(file_name)
                stopped.append(str(item.get("name") or file_name))
            freed = _folder_size(real)
            viewers = [(key, value) for key, value in self.viewers.items()
                       if os.path.realpath(key[0]) == real]
            for key, _ in viewers:
                self.viewers.pop(key, None)
            for _, (server, _port) in viewers:
                stop_viewer(server)
            try:
                shutil.rmtree(real)
            except OSError as exc:
                raise ValueError("Could not delete the folder: %s" % exc) from exc
        return {"ok": True, "name": name, "freed": freed,
                "stopped_servers": stopped}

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

    def open_target(self, payload):
        target = str(payload.get("target") or "")
        with self.lock:
            result = self.result or {}
        if target == "site":
            site_dir = result.get("site_dir") or ""
            if not site_dir:
                raise ValueError("There is nothing to open yet.")
            return self._open_site(site_dir, result.get("start_file") or "")
        if target == "site-path":
            return self._open_site(str(payload.get("path") or ""),
                                   str(payload.get("start") or ""))
        if target == "folder":
            path = result.get("site_dir") or self.out_root
        elif target == "path":
            path = str(payload.get("path") or "")
        else:
            raise ValueError("Unknown open target.")
        return self._open(path)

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

    def pick_server_folder(self):
        folder = self._choose_path("Choose a folder for a local server")
        return {"path": folder or None}

    # ---- local servers -----------------------------------------------

    def servers_status(self):
        return self.servers.status()

    def _saved_site_dir(self, name):
        name = str(name or "").strip()
        if (not name or name in (".", "..") or name.startswith(".")
                or "/" in name or "\\" in name or "\x00" in name):
            raise ValueError("Choose a saved site.")
        root = os.path.realpath(self.out_root)
        target = os.path.join(self.out_root, name)
        if os.path.islink(target):
            raise ValueError("That folder is not a saved site.")
        real = os.path.realpath(target)
        if os.path.dirname(real) != root or real == root:
            raise ValueError("That folder is outside the download folder.")
        if not os.path.isdir(real) or not _is_saved_site(real):
            raise ValueError("That folder is not a saved site.")
        return real

    def save_server(self, payload):
        site_name = str(payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(site_name) if site_name else ""
        if site_dir:
            self._site_profile_policy(site_dir).block_save(payload)
        saved = self.servers.save(payload)
        linked = False
        if site_dir:
            if _same_folder(saved.get("folder"), site_dir):
                _set_site_server_file(site_dir, saved.get("file") or "")
                linked = True
                if saved.get("mode") in ("files", "relay"):
                    marker = _site_marker(site_dir)
                    if not _site_connection_choice(marker):
                        _set_site_connection(
                            site_dir,
                            "relay" if saved.get("mode") == "relay" else "saved")
                    start_rel = _site_file_rel(site_dir, saved.get("start"))
                    if start_rel:
                        marker = _site_marker(site_dir)
                        marker["start"] = start_rel
                        marker["preferred_start"] = start_rel
                        _write_site_marker(site_dir, marker)
        result = self.servers.status()
        result["saved"] = saved
        if site_dir:
            if linked:
                chosen = saved
            else:
                chosen = self._site_profile_policy(site_dir).chosen or {}
            connection = _site_connection(site_dir, chosen)
            result["site"] = {
                "name": site_name,
                "linked": linked,
                "server_file": chosen.get("file") or "",
                "server_name": chosen.get("name") or chosen.get("file") or "",
                "start": _site_start_rel(site_dir, _site_marker(site_dir), chosen),
                "connection": connection,
                "relay": connection == "relay",
            }
        return result

    def select_site_server(self, payload):
        site_name = str(payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(site_name)
        file_name = os.path.basename(str(payload.get("file") or "").strip())
        profile = self.servers.profile(file_name)
        if not _same_folder(profile.get("folder"), site_dir):
            raise ValueError("That server does not use this saved site's folder.")
        _set_site_server_file(site_dir, file_name)
        if profile.get("mode") in ("files", "relay"):
            if not _site_connection_choice(_site_marker(site_dir)):
                _set_site_connection(
                    site_dir,
                    "relay" if profile.get("mode") == "relay" else "saved")
            start_rel = _site_file_rel(site_dir, profile.get("start"))
            if start_rel:
                marker = _site_marker(site_dir)
                marker["start"] = start_rel
                marker["preferred_start"] = start_rel
                _write_site_marker(site_dir, marker)
        result = self.servers.status()
        connection = _site_connection(site_dir, profile)
        result["site"] = {
            "name": site_name,
            "linked": True,
            "server_file": file_name,
            "server_name": profile.get("name") or file_name,
            "start": _site_start_rel(site_dir, _site_marker(site_dir), profile),
            "connection": connection,
            "relay": connection == "relay",
        }
        return result

    def _server_relay_choice(self, file_name, profile):
        """The saved site's connection choice for its linked server profile."""
        folder = str(profile.get("folder") or "").strip()
        if not folder:
            return None
        folder = os.path.abspath(os.path.expanduser(folder))
        if not os.path.isdir(folder) or not _is_saved_site(folder):
            return None
        return self._site_profile_policy(folder).relay_override(file_name, profile)

    def start_server(self, payload):
        file_name = str(payload.get("file") or "")
        profile = self.servers.profile(file_name)
        with self.lock:
            result = self.servers.start(
                file_name, relay=self._server_relay_choice(file_name, profile))
            status = self.servers.status()
        status["server"] = result
        return status

    def stop_server(self, payload):
        self.servers.stop(str(payload.get("file") or ""))
        return self.servers.status()

    def delete_server(self, payload):
        self.servers.delete(str(payload.get("file") or ""))
        return self.servers.status()

    def open_server(self, payload):
        return self.servers.open(str(payload.get("file") or ""))

    def check_server_folder(self, payload):
        folder = str(payload.get("folder") or "").strip()
        if not folder:
            raise ValueError("Choose a folder first.")
        preferred = str(payload.get("template") or "").strip()
        return servers.recommend(folder, preferred=preferred)

    def save_live_copy(self, payload):
        target = str(payload.get("target") or payload.get("url") or "").strip()
        if not target:
            raise ValueError("Enter the live address first.")
        with self.lock:
            if self.running:
                raise ValueError("A download is already running. Wait for it to finish.")
        cookies = str(payload.get("cookies") or "").strip()
        browser = str(self.preferences.get("chrome_path") or "").strip()
        return livecopy.save_readonly_copy(
            target, self.out_root, cookies_file=cookies, browser=browser)

    def stop_site_viewer(self, payload):
        """Stop the built-in local viewer for one saved site."""
        name = str(payload.get("name") or "").strip()
        site_dir = self._saved_site_dir(name)
        real = os.path.realpath(site_dir)
        with self.lock:
            keys = [key for key in self.viewers
                    if os.path.realpath(key[0]) == real]
            viewers = [self.viewers.pop(key) for key in keys]
        for server, _port in viewers:
            stop_viewer(server)
        return {"ok": True, "stopped": len(viewers),
                "site": self._recent_site(name)}

    def write_server_starter(self, payload):
        folder = str(payload.get("folder") or "").strip()
        if not folder:
            raise ValueError("Choose a folder first.")
        path, created = code_runner.write_starter_server(folder)
        return {"path": path, "created": created,
                "start": code_runner.STARTER_NAME}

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

    def _path_allowed(self, path):
        target = os.path.realpath(os.path.expanduser(path))
        roots = {os.path.realpath(self.out_root)}
        with self.lock:
            result = self.result or {}
        if result.get("site_dir"):
            roots.add(os.path.realpath(os.path.dirname(result["site_dir"])))
        for root in roots:
            try:
                if os.path.commonpath([root, target]) == root:
                    return True
            except ValueError:
                continue
        return False

    def _open(self, path):
        if not path:
            raise ValueError("There is nothing to open yet.")
        target = os.path.realpath(os.path.expanduser(path))
        if not self._path_allowed(target):
            raise ValueError("That file is outside the download folder.")
        if not os.path.exists(target):
            raise ValueError("That file is no longer on disk.")
        if not open_folder(target):
            raise ValueError("Could not open it.")
        return {"ok": True}

    def _open_site(self, site_dir, start_file=""):
        folder = os.path.realpath(os.path.expanduser(str(site_dir or "")))
        profile = None
        if folder and os.path.isdir(folder):
            profile = self._site_profile_policy(folder).require_open()
        connection = _site_connection(folder, profile)
        relay = connection == "relay"
        if profile is None:
            return self._open_viewer(site_dir, start_file, relay=relay)
        if not self._path_allowed(folder):
            raise ValueError("That folder is outside the download folder.")
        file_name = str(profile.get("file") or "")
        if not file_name:
            raise ValueError("That server is not in the list.")
        with self.lock:
            if profile.get("mode") in ("files", "relay"):
                started = self.servers.start(file_name, relay=relay)
            else:
                started = self.servers.start(file_name)
            if started.get("kind") == "open":
                return {"ok": True, "url": started.get("url") or "",
                        "server": file_name}
            opened = self.servers.open(file_name)
        return {"ok": True, "url": opened.get("url") or "",
                "server": file_name}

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


def _is_saved_site(path):
    """A folder SiteGrab saved: it has a marker or a start page."""
    if os.path.isfile(os.path.join(path, ".sitegrab")):
        return True
    return any(os.path.isfile(os.path.join(path, name))
               for name in ("index.html", "index.htm"))


def _site_file_rel(site_dir, value):
    """A saved file inside the site folder, as a safe relative path."""
    raw = str(value or "").strip().replace("\\", "/").lstrip("/")
    parts = [part for part in raw.split("/") if part]
    if (not parts or any(part in (".", "..") or part.startswith(".")
                        or "\x00" in part for part in parts)):
        return ""
    root = os.path.realpath(site_dir)
    target = os.path.realpath(os.path.join(root, *parts))
    try:
        inside = os.path.commonpath([root, target]) == root
    except ValueError:
        inside = False
    if not inside or not os.path.isfile(target):
        return ""
    return "/".join(parts)


def _site_start_rel(site_dir, marker, profile=None):
    """The one start page used by Overview, Opening and Open."""
    if profile and profile.get("mode") in ("files", "relay"):
        selected = _site_file_rel(site_dir, profile.get("start"))
        if selected:
            return selected
    marker = marker if isinstance(marker, dict) else {}
    for key in ("preferred_start", "start"):
        selected = _site_file_rel(site_dir, marker.get(key))
        if selected:
            return selected
    for name in ("index.html", "index.htm"):
        if os.path.isfile(os.path.join(site_dir, name)):
            return name
    return ""


def _start_choices(site_dir):
    """Saved pages that can be the start page, relative to the site folder."""
    found = []
    for root, dirs, files in os.walk(site_dir):
        dirs[:] = sorted(name for name in dirs
                         if not name.startswith(".") and name != "_external")
        for filename in sorted(files):
            if not filename.lower().endswith((".html", ".htm")):
                continue
            rel = os.path.relpath(os.path.join(root, filename), site_dir)
            rel = rel.replace(os.sep, "/")
            if rel.startswith("..") or rel.startswith("."):
                continue
            found.append(rel)
            if len(found) >= 400:
                return sorted(found, key=lambda item: (
                    item not in ("index.html", "index.htm"), item))
    return sorted(found, key=lambda item: (item not in ("index.html", "index.htm"), item))


def _site_update_settings(values, url=""):
    """Check and normalize the settings used for the next site update."""
    data = values if isinstance(values, dict) else {}
    depth = _number(data.get("depth"), 0, 30, 5)
    pages = _number(data.get("pages"), 1, 200000, 500)
    render_js = bool(data.get("render_js", True))
    render_scroll = bool(data.get("render_scroll", False)) and render_js
    include = str(data.get("include") or "")
    exclude = str(data.get("exclude") or "")
    for pattern in _patterns(include) + _patterns(exclude):
        re.compile(pattern)
    raw_pages = data.get("selected_pages")
    if isinstance(raw_pages, str):
        raw_pages = [item.strip() for item in re.split(r"[\n,]+", raw_pages)
                     if item.strip()]
    if raw_pages is None:
        selected = []
    elif not isinstance(raw_pages, list):
        raise ValueError("Pick pages from this saved site.")
    elif not raw_pages:
        selected = []
    else:
        if not url:
            raise ValueError("This saved site has no original address.")
        selected = list(_selected_pages({"selected_pages": raw_pages}, url))
    return {
        "depth": depth,
        "pages": pages,
        "render_js": render_js,
        "render_scroll": render_scroll,
        "include": include.strip(),
        "exclude": exclude.strip(),
        "selected_pages": selected,
    }


def _site_marker(site_dir):
    try:
        with open(os.path.join(site_dir, paths.MARKER_NAME), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _site_server_file(site_dir):
    return str(_site_marker(site_dir).get("server") or "").strip()


def _same_folder(folder_text, site_dir):
    text = str(folder_text or "").strip()
    if not text or not site_dir:
        return False
    try:
        return (os.path.realpath(os.path.expanduser(text))
                == os.path.realpath(site_dir))
    except OSError:
        return False


class _SiteProfilePolicy:
    """The one rule for the server profile that controls a saved site."""

    def __init__(self, site_dir, servers):
        self.site_dir = site_dir
        self.selected = _site_server_file(site_dir)
        self.chosen = servers.profile_for_folder(site_dir, self.selected)
        self.exact = servers.matching_profiles(site_dir)
        chosen_selected = bool(self.chosen and self.selected
                               and self.chosen.get("file") == self.selected)
        self.ambiguous = len(self.exact) > 1 and not chosen_selected
        if self.ambiguous:
            self.chosen = None

    def _selection_error(self, tail):
        return ValueError("Several server profiles use this folder. " + tail)

    def require_change(self, label):
        if self.ambiguous:
            raise self._selection_error(
                "Choose one under Advanced before changing the %s." % label)
        return self.chosen

    def require_open(self):
        if self.ambiguous:
            raise self._selection_error(
                "Open Settings for this site and choose one.")
        return self.chosen

    def block_save(self, payload):
        if not self.ambiguous:
            return
        requested_file = os.path.basename(
            str(payload.get("file") or "").strip())
        exact_files = {item.get("file") for item in self.exact}
        if (_same_folder(payload.get("folder"), self.site_dir)
                or (requested_file and requested_file in exact_files)):
            raise self._selection_error(
                "Choose one under Advanced before saving changes to this site.")

    def relay_override(self, file_name, profile):
        """The explicit site connection choice for a server start, or None."""
        if profile.get("mode") not in ("files", "relay"):
            return None
        folder = str(profile.get("folder") or "").strip()
        if not folder:
            return None
        folder = os.path.abspath(os.path.expanduser(folder))
        if (not os.path.isdir(folder) or not _is_saved_site(folder)
                or os.path.realpath(folder) != os.path.realpath(self.site_dir)):
            return None
        if self.selected and self.selected != file_name:
            return None
        choice = _site_connection_choice(_site_marker(self.site_dir))
        return (choice == "relay") if choice else None


def _write_site_marker(site_dir, marker):
    paths.write_site_marker(site_dir, marker)


def _set_site_server_file(site_dir, file_name):
    marker = _site_marker(site_dir)
    marker["server"] = str(file_name or "").strip()
    _write_site_marker(site_dir, marker)


def _site_connection_choice(marker):
    """The explicit site connection choice, or an empty string if unset."""
    marker = marker if isinstance(marker, dict) else {}
    value = str(marker.get("connection") or "").strip().lower()
    if value in ("saved", "relay"):
        return value
    if marker.get("relay") is True:
        return "relay"
    if marker.get("relay") is False:
        return "saved"
    return ""


def _site_connection(site_dir, profile=None):
    """Return "relay" or "saved" for this saved site."""
    choice = _site_connection_choice(_site_marker(site_dir))
    if choice:
        return choice
    if profile and profile.get("mode") == "relay":
        return "relay"
    return "saved"


def _set_site_connection(site_dir, connection):
    marker = _site_marker(site_dir)
    marker["connection"] = "relay" if connection == "relay" else "saved"
    marker.pop("relay", None)
    _write_site_marker(site_dir, marker)


def _folder_size(path):
    """Total bytes of the regular files in a folder. Do not follow symlinks."""
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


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
