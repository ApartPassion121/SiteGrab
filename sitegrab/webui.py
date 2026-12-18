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
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlsplit

from . import __app_name__, __version__, ai, code_runner, livecopy, paths, render, servers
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
    def __init__(self, out_root, prefill=""):
        self.out_root = os.path.abspath(os.path.expanduser(out_root))
        os.makedirs(self.out_root, exist_ok=True)
        self.prefill = prefill or ""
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
            try:
                browser = render.find_browser()
            except Exception:
                browser = ""
            if not browser:
                render_js = False
                render_scroll = False
                self.render_note = ("Chrome was not found, so pages were saved without "
                                    "Chrome. Install Google Chrome to use the Chrome tick.")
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
                start_rel = str(marker.get("start") or "")
                if start_rel:
                    saved_start = os.path.join(entry.path, *start_rel.split("/"))
                    start_file = saved_start if os.path.exists(saved_start) else ""
            if not os.path.exists(start_file):
                start_file = ""
            chosen = self.servers.profile_for_folder(
                entry.path, str(marker.get("server") or ""))
            server_items = [
                {"file": item.get("file") or "",
                 "name": item.get("name") or item.get("file") or "",
                 "running": bool(item.get("running"))}
                for item in self.servers.using_folder(entry.path)
            ]
            connection = _site_connection(entry.path, chosen)
            items.append({
                "name": entry.name,
                "path": entry.path,
                "modified": modified,
                "start_file": start_file,
                "read_only": read_only,
                "size": _folder_size(entry.path),
                "servers": server_items,
                "server_file": (chosen or {}).get("file") or "",
                "server_name": (chosen or {}).get("name") or "",
                "connection": connection,
                "relay": connection == "relay",
            })
        items.sort(key=lambda item: item["modified"], reverse=True)
        return {"sites": items, "out_root": self.out_root}

    def _sync_profile_connection(self, profile, connection):
        """Keep a Files or Live relay profile in step with the site choice."""
        if not profile or profile.get("mode") not in ("files", "relay"):
            return profile
        wanted = "relay" if connection == "relay" else "files"
        if profile.get("mode") == wanted:
            return profile
        if wanted == "relay":
            if profile.get("cookies"):
                template = "relay-auth"
            elif profile.get("spa"):
                template = "relay-spa"
            else:
                template = "relay"
        else:
            if profile.get("read_only"):
                template = "forms"
            elif profile.get("spa"):
                template = "spa"
            else:
                template = "files"
        values = {key: profile.get(key, "") for key in servers.PROFILE_KEYS}
        values.update({
            "file": profile.get("file", ""),
            "template": template,
            "mode": wanted,
            "port": profile.get("port", 0),
            "spa": "yes" if profile.get("spa") else "no",
            "read_only": "yes" if profile.get("read_only") else "no",
        })
        if wanted == "files":
            values["cookies"] = ""
            values["target"] = ""
        self.servers.save(values)
        return self.servers.profile(profile.get("file"))

    def set_site_connection(self, payload):
        site_name = str(payload.get("name") or payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(site_name)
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
        chosen = self.servers.profile_for_folder(
            site_dir, _site_server_file(site_dir))
        if connection == "relay":
            has_target = bool(chosen and str(chosen.get("target") or "").strip())
            has_address = bool(str(_site_marker(site_dir).get("url") or "").strip())
            if not has_target and not has_address:
                raise ValueError(
                    "This saved site has no live address. Use saved files, "
                    "or save the site again to keep its address.")
        if chosen is not None:
            chosen = self._sync_profile_connection(chosen, connection)
        _set_site_connection(site_dir, connection)
        result = self.servers.status()
        current = _site_connection(site_dir, chosen)
        result["site"] = {"name": site_name, "connection": current,
                          "relay": current == "relay"}
        return result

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
        with self.lock:
            old_queue = os.path.abspath(self._queue_path())
            self.out_root = folder
            self._save_queue()
            if os.path.abspath(self._queue_path()) != old_queue:
                try:
                    os.remove(old_queue)
                except OSError:
                    pass
        return {"path": folder}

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
        saved = self.servers.save(payload)
        linked = False
        if site_dir:
            try:
                same = (os.path.realpath(os.path.expanduser(
                    str(saved.get("folder") or ""))) == os.path.realpath(site_dir))
            except OSError:
                same = False
            if same:
                _set_site_server_file(site_dir, saved.get("file") or "")
                linked = True
                if saved.get("mode") in ("files", "relay"):
                    _set_site_connection(
                        site_dir,
                        "relay" if saved.get("mode") == "relay" else "saved")
        result = self.servers.status()
        result["saved"] = saved
        if site_dir:
            if linked:
                chosen = saved
            else:
                chosen = self.servers.profile_for_folder(
                    site_dir, _site_server_file(site_dir)) or {}
            connection = _site_connection(site_dir, chosen)
            result["site"] = {
                "name": site_name,
                "linked": linked,
                "server_file": chosen.get("file") or "",
                "server_name": chosen.get("name") or chosen.get("file") or "",
                "connection": connection,
                "relay": connection == "relay",
            }
        return result

    def select_site_server(self, payload):
        site_name = str(payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(site_name)
        file_name = os.path.basename(str(payload.get("file") or "").strip())
        profile = self.servers.profile(file_name)
        folder = str(profile.get("folder") or "").strip()
        try:
            same = bool(folder) and (
                os.path.realpath(os.path.expanduser(folder))
                == os.path.realpath(site_dir))
        except OSError:
            same = False
        if not same:
            raise ValueError("That server does not use this saved site's folder.")
        _set_site_server_file(site_dir, file_name)
        if profile.get("mode") in ("files", "relay"):
            _set_site_connection(
                site_dir, "relay" if profile.get("mode") == "relay" else "saved")
        result = self.servers.status()
        connection = _site_connection(site_dir, profile)
        result["site"] = {
            "name": site_name,
            "linked": True,
            "server_file": file_name,
            "server_name": profile.get("name") or file_name,
            "connection": connection,
            "relay": connection == "relay",
        }
        return result

    def start_server(self, payload):
        file_name = str(payload.get("file") or "")
        with self.lock:
            result = self.servers.start(file_name)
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
        return livecopy.save_readonly_copy(target, self.out_root, cookies_file=cookies)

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
            profile = self.servers.profile_for_folder(
                folder, _site_server_file(folder))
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


def _site_marker(site_dir):
    try:
        with open(os.path.join(site_dir, ".sitegrab"), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _site_server_file(site_dir):
    return str(_site_marker(site_dir).get("server") or "").strip()


def _write_site_marker(site_dir, marker):
    path = os.path.join(site_dir, ".sitegrab")
    temp = ""
    try:
        fd, temp = tempfile.mkstemp(prefix=".sitegrab-", dir=site_dir, text=True)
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


def _set_site_server_file(site_dir, file_name):
    marker = _site_marker(site_dir)
    marker["server"] = str(file_name or "").strip()
    _write_site_marker(site_dir, marker)


def _site_connection(site_dir, profile=None):
    """Return "relay" or "saved" for this saved site."""
    marker = _site_marker(site_dir)
    value = str(marker.get("connection") or "").strip().lower()
    if value in ("saved", "relay"):
        return value
    if marker.get("relay") is True:
        return "relay"
    if marker.get("relay") is False:
        return "saved"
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


def run_gui(out_root, port=8765, open_browser=True, prefill=""):
    app = App(out_root, prefill)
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


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{app}} - save a website to read later</title>
<style>
:root{--bg:#f5f5f7;--card:#ffffff;--text:#1d1d1f;--muted:#6e6e73;--line:#e3e3e8;--hover:#f0f0f4;--accent:#0071e3;--accent2:#0077ed;--ok:#28a745;--err:#d70015;--shadow:0 1px 2px rgba(0,0,0,.04),0 10px 30px rgba(0,0,0,.06)}
@media (prefers-color-scheme:dark){:root{--bg:#000000;--card:#1c1c1e;--text:#f5f5f7;--muted:#98989d;--line:#2c2c2e;--hover:#2c2c2e;--accent:#0a84ff;--accent2:#409cff;--ok:#30d158;--err:#ff453a;--shadow:0 1px 2px rgba(0,0,0,.5),0 12px 40px rgba(0,0,0,.5)}}
*{box-sizing:border-box}
html,body{margin:0}
body{background:var(--bg);color:var(--text);font:15px/1.45 -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:830px;margin:0 auto;padding:44px 22px 70px}
.head{display:flex;gap:14px;align-items:center;margin-bottom:26px}
.logo{width:46px;height:46px;border-radius:13px;background:linear-gradient(160deg,#4aa8ff,#0062cc);color:#fff;font-size:25px;line-height:44px;text-align:center;box-shadow:0 6px 18px rgba(0,113,227,.28);font-weight:700;user-select:none}
h1{font-size:26px;letter-spacing:-.4px;margin:0}
.tagline{margin:2px 0 0;color:var(--muted);font-size:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:22px;box-shadow:var(--shadow);margin-bottom:18px}
label{display:block;font-size:13px;font-weight:600}
input[type=text],input[type=number],input[type=password],select,textarea{width:100%;margin-top:6px;padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--bg);color:var(--text);font:inherit;outline:none}
input[type=text]:focus,input[type=number]:focus,input[type=password]:focus,select:focus,textarea:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(0,113,227,.14)}
select{appearance:none;-webkit-appearance:none;background-image:linear-gradient(45deg,transparent 50%,var(--muted) 50%),linear-gradient(135deg,var(--muted) 50%,transparent 50%);background-position:calc(100% - 18px) 18px,calc(100% - 13px) 18px;background-size:5px 5px,5px 5px;background-repeat:no-repeat;padding-right:34px}
.url-row{display:flex;gap:10px;margin-top:8px}
.url-row input{flex:1;font-size:16px;padding:12px 14px}
.url-row button{flex-shrink:0}
button{font:inherit;border-radius:10px;border:1px solid transparent;padding:9px 16px;cursor:pointer;transition:transform .06s ease,background .15s ease}
button:active{transform:scale(.98)}
button:disabled{opacity:.45;cursor:default}
.primary{background:var(--accent);color:#fff;font-weight:600}
.primary:hover{background:var(--accent2)}
.ghost{background:transparent;border-color:var(--line);color:var(--text)}
.ghost:hover{background:var(--hover)}
.danger{color:var(--err)}
.hint{color:var(--muted);font-size:12.5px;margin:8px 0 0}
.folder-row{display:flex;align-items:center;gap:8px;margin-top:14px;flex-wrap:wrap;font-size:12.5px;color:var(--muted)}
.folder-row code{background:var(--bg);border:1px solid var(--line);padding:3px 7px;border-radius:7px;font-size:12px;overflow-wrap:anywhere;color:var(--text)}
.small-btn{padding:3px 10px;font-size:12px}
details{margin-top:14px;border-top:1px solid var(--line);padding-top:12px}
summary{cursor:pointer;font-size:13px;font-weight:600;color:var(--muted);outline:none}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:14px}
.grid .wide,.grid .check{grid-column:1/-1}
label.check{display:flex;align-items:center;gap:8px;font-weight:500}
label.check input{width:16px;height:16px;margin:0;accent-color:var(--accent)}
.field-row{display:flex;gap:8px;align-items:center;margin-top:6px}
.field-row input{margin-top:0}
.field-row button{flex-shrink:0}
.badge{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:2px 8px;font-size:11px;color:var(--muted);white-space:nowrap}
.badge.on{color:var(--ok);border-color:var(--ok)}
.error-text{color:var(--err);font-size:12px;white-space:pre-wrap;overflow-wrap:anywhere}
.server-url{font:11.5px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--muted);overflow-wrap:anywhere;max-width:100%}
.server-url a{color:var(--accent)}
.server-log{font:11px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:8px 10px;max-height:180px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;margin:6px 0 0;width:100%}
.server-note{font-size:12px;color:var(--muted);margin:6px 0 0}
#server-check-result,#server-message{white-space:pre-wrap;overflow-wrap:anywhere}
#server-connection-row{border:1px solid var(--line);border-radius:12px;padding:10px 12px;margin:10px 0 12px}
#server-connection-row legend{font-size:12px;font-weight:600;padding:0 5px}
#server-connection-row label.check{margin-top:6px}
#server-connection-row .hint{margin:8px 0 0}
#result-text{white-space:pre-wrap;overflow-wrap:anywhere}
#ai-preview{height:auto;max-height:220px}
textarea{resize:vertical;min-height:38px;font-size:13px}
.job-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.job-url{font-weight:600;font-size:14px;overflow-wrap:anywhere}
.small{font-size:12.5px}
.bar{margin:14px 0 12px;height:6px;background:var(--line);border-radius:99px;overflow:hidden;position:relative}
.bar-fill{position:absolute;top:0;bottom:0;width:35%;border-radius:99px;background:linear-gradient(90deg,var(--accent),#64d2ff);animation:slide 1.2s ease-in-out infinite}
.bar.done .bar-fill{width:100%;animation:none;background:var(--ok)}
.bar.error .bar-fill{width:100%;animation:none;background:var(--err)}
.bar.paused .bar-fill{width:100%;animation:none;background:var(--muted)}
@keyframes slide{0%{transform:translateX(-110%)}100%{transform:translateX(320%)}}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:6px 0 12px}
.stats div{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:8px 10px;text-align:center}
.stats b{display:block;font-size:15px}
.stats span{font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
.log{font:11.5px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--bg);color:var(--muted);border:1px solid var(--line);border-radius:10px;padding:10px 12px;height:190px;overflow:auto;margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
.log .err{color:var(--err)}
.log .warn{color:#a34e00}
.log .file{color:var(--text)}
@media (prefers-color-scheme:dark){.log .warn{color:#ff9f0a}}
.result{margin:2px 0 14px;border-top:1px solid var(--line);padding-top:14px}
.result p{margin:0 0 10px;font-size:13.5px}
.row{display:flex;gap:8px;flex-wrap:wrap}
.recent{list-style:none;margin:10px 0 0;padding:0}
.recent li{display:flex;align-items:center;gap:10px;padding:9px 0;border-top:1px solid var(--line);font-size:13px;flex-wrap:wrap}
.recent li:first-child{border-top:none}
.recent .name{font-weight:600;overflow-wrap:anywhere}
.recent .date{color:var(--muted);font-size:12px}
.recent .size{color:var(--muted);font-size:12px;white-space:nowrap}
.recent .actions{display:flex;gap:6px;margin-left:auto;flex-shrink:0}
.card-title{display:flex;justify-content:space-between;align-items:center;font-weight:600;font-size:14px}
.picker-groups{margin-top:12px;display:grid;gap:8px;max-height:440px;overflow:auto}
.picker-group{border:1px solid var(--line);border-radius:10px;background:var(--bg);padding:6px 10px}
.picker-head{display:flex;align-items:flex-start;gap:8px}
.picker-head input[type=checkbox]{width:15px;height:15px;margin:3px 0 0;accent-color:var(--accent);flex-shrink:0}
.picker-head details{flex:1;min-width:0;margin:0;border:none;padding:0}
.picker-head summary{color:var(--text);font-weight:600;font-size:13px;display:flex;align-items:center;gap:6px;overflow-wrap:anywhere}
.picker-pages{list-style:none;margin:8px 0 4px;padding:0 0 0 22px;display:grid;gap:5px}
.picker-pages label{display:flex;align-items:flex-start;gap:8px;font-weight:400;font-size:12.5px;cursor:pointer;overflow-wrap:anywhere}
.picker-pages input{width:15px;height:15px;margin:1px 0 0;accent-color:var(--accent);flex-shrink:0}
#picker-note,#picker-message{white-space:pre-wrap;overflow-wrap:anywhere}
.readonly-offer{margin:12px 0 4px;padding:12px;border:1px solid var(--line);border-radius:12px;background:var(--bg)}
.readonly-offer p{margin:0 0 8px}
.hidden{display:none!important}
footer{color:var(--muted);font-size:12px;text-align:center;margin-top:26px}
footer button{background:none;border:none;color:var(--muted);text-decoration:underline;padding:0;font-size:12px}
footer a{color:var(--muted)}
@media (max-width:560px){.grid{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,1fr)}.url-row{flex-direction:column}.url-row button{width:100%}}
</style>
</head>
<body>
<div class="wrap">

  <header class="head">
    <div class="logo">↓</div>
    <div>
      <h1>{{app}}</h1>
      <p class="tagline">Save a whole website and read it later. Free.</p>
    </div>
  </header>

  <form id="form" class="card">
    <label for="url">Website address</label>
    <div class="url-row">
      <input id="url" type="text" placeholder="https://example.com" autocomplete="off" spellcheck="false">
      <button id="go" class="primary" type="submit">Download</button>
      <button id="queue-add" class="ghost" type="button">Add to queue</button>
    </div>
    <p class="hint">SiteGrab saves pages, images, styles, scripts and fonts. Links point to the local copy.</p>
    <div class="folder-row">
      <span>Save to</span>
      <code id="out">{{out}}</code>
      <button type="button" id="pick" class="ghost small-btn">Change…</button>
    </div>
    <label class="check" style="margin-top:14px"><input id="render" type="checkbox" checked> Render pages in Chrome (on by default; runs page scripts and saves the text they make)</label>
    <label class="check" style="margin-top:8px"><input id="render-scroll" type="checkbox"> Scroll each page in Chrome to load pictures and text that appear on scroll (slower)</label>
    <details>
      <summary>Options</summary>
      <div class="grid">
        <label>Depth <span class="hint" style="display:inline">links to follow</span>
          <input id="depth" type="number" min="0" max="30" value="5">
        </label>
        <label>Max pages
          <input id="pages" type="number" min="1" max="200000" value="500">
        </label>
        <label>Parallel downloads
          <input id="threads" type="number" min="1" max="8" value="8">
        </label>
        <label>Pause between requests <span class="hint" style="display:inline">seconds</span>
          <input id="wait" type="number" min="0" max="30" step="0.25" value="0">
        </label>
        <label class="check"><input id="external" type="checkbox"> Also download files from other sites</label>
        <label class="check"><input id="overwrite" type="checkbox"> Replace files that are already saved</label>
        <label class="check wide"><input id="sitemap" type="checkbox" checked> Read sitemaps for more pages (depth 1 and up)</label>
        <label class="check wide"><input id="ignore-robots" type="checkbox"> Ignore robots.txt (only with permission)</label>
        <label class="wide">User-Agent (optional; empty = Chrome on macOS)
          <input id="user-agent" type="text" placeholder="Default: Chrome on macOS" spellcheck="false">
        </label>
        <label class="wide">Sign-in cookies file (JSON, optional, used with Chrome render)
          <input id="cookies" type="text" placeholder="/Users/you/cookies.json" spellcheck="false">
        </label>
        <label class="wide">Skip links that match (one pattern per line)
          <textarea id="exclude" rows="2" placeholder="/tag/&#10;/print/"></textarea>
        </label>
        <label class="wide">Only follow links that match
          <textarea id="include" rows="2" placeholder="/docs/&#10;/blog/"></textarea>
        </label>
      </div>
      <p class="hint">Patterns are regular expressions. Leave them empty to take everything on the site.</p>
    </details>
  </form>

  <section id="job" class="card hidden">
    <div class="job-head">
      <div>
        <div id="job-url" class="job-url"></div>
        <div id="job-state" class="small" style="color:var(--muted)">Starting…</div>
      </div>
      <button id="pause" class="ghost small-btn hidden" type="button">Pause</button>
      <button id="resume" class="primary small-btn hidden" type="button">Resume</button>
      <button id="stop" class="ghost danger small-btn hidden" type="button">Stop</button>
    </div>
    <div id="bar" class="bar"><div class="bar-fill"></div></div>
    <div class="stats">
      <div><b id="s-pages">0</b><span>pages</span></div>
      <div><b id="s-files">0</b><span>files</span></div>
      <div><b id="s-size">0 B</b><span>saved</span></div>
      <div><b id="s-errors">0</b><span>errors</span></div>
    </div>
    <div id="result" class="result hidden">
      <p id="result-text"></p>
      <div class="row">
        <button id="open-site" class="primary" type="button">Open site</button>
        <button id="open-folder" class="ghost" type="button">Show in Finder</button>
        <button id="copy-path" class="ghost" type="button">Copy folder path</button>
      </div>
    </div>
    <pre id="log" class="log" aria-live="polite"></pre>
  </section>

  <section id="queue-card" class="card hidden">
    <div class="card-title">Queue
      <span id="queue-count" class="badge"></span>
    </div>
    <p class="hint">Addresses wait here and start one by one. Each queued address uses the options in the form when you add it.</p>
    <ul id="queue-list" class="recent"></ul>
    <div class="row" style="margin-top:10px">
      <button id="queue-start" class="primary small-btn hidden" type="button">Start queue</button>
      <button id="queue-clear" class="ghost small-btn" type="button">Clear queue</button>
    </div>
  </section>
  <p id="queue-message" class="hint"></p>

  <section id="picker" class="card hidden">
    <div class="card-title">Choose pages
      <span id="picker-count" class="badge"></span>
    </div>
    <p id="picker-note" class="hint"></p>
    <div class="row" style="margin-top:10px;align-items:center">
      <button id="picker-all" class="ghost small-btn" type="button">Select all</button>
      <button id="picker-none" class="ghost small-btn" type="button">Select none</button>
      <span id="picker-selected" class="small" style="color:var(--muted)"></span>
    </div>
    <div id="picker-groups" class="picker-groups"></div>
    <div class="row" style="margin-top:14px">
      <button id="picker-start" class="primary" type="button">Download selected pages</button>
      <button id="picker-cancel" class="ghost" type="button">Cancel</button>
    </div>
    <p id="picker-message" class="hint"></p>
  </section>

  <section class="card">
    <div class="card-title">Recent downloads
      <button id="refresh" class="ghost small-btn" type="button">Refresh</button>
    </div>
    <ul id="recent" class="recent"><li class="small" style="color:var(--muted)">No downloads yet.</li></ul>
  </section>

  <section id="server-card" class="card">
    <div class="card-title">Local servers
      <button id="server-refresh" class="ghost small-btn" type="button">Refresh</button>
    </div>
    <p id="server-site-note" class="hint hidden"></p>
    <fieldset id="server-connection-row" class="hidden">
      <legend>Connection for this saved site</legend>
      <div id="server-connection-choices">
        <label class="check"><input id="site-connection-saved" type="radio" name="site-connection" value="saved" checked> Use saved files</label>
        <label class="check"><input id="site-connection-relay" type="radio" name="site-connection" value="relay"> Fill missing files from the live site (needs internet)</label>
        <p class="hint">The relay is off with Use saved files. Saved scripts can still make their own network requests; SiteGrab does not block them. A mode is not fully offline unless network access is blocked and tested.</p>
      </div>
      <p id="server-connection-note" class="hint hidden"></p>
    </fieldset>
    <p class="hint">Choose a template and a folder. Nothing starts by itself. The folder check is a hint: it reads saved files only and cannot find every request that a script builds while it runs. It marks one likely template and says why, and it runs when you press Start.</p>
    <div class="grid">
      <label id="server-site-choice-row" class="wide hidden">Configuration for this site
        <select id="server-site-choice"></select>
      </label>
      <label class="wide">Template
        <select id="server-template"></select>
      </label>
      <p id="server-template-desc" class="hint wide"></p>
      <label>Name
        <input id="server-name" type="text" maxlength="80" placeholder="My local site">
      </label>
      <label id="server-port-row">Port
        <input id="server-port" type="number" min="0" max="65535" value="0">
      </label>
      <div id="server-folder-row" class="wide">
        <label id="server-folder-label">Folder
          <span class="field-row">
            <input id="server-folder" type="text" placeholder="/Users/you/Sites/example" spellcheck="false">
            <button id="server-pick" class="ghost" type="button">Choose…</button>
          </span>
        </label>
      </div>
      <label id="server-start-row" class="wide">Start file
        <span class="field-row">
          <input id="server-start" type="text" placeholder="index.html" spellcheck="false">
          <button id="server-starter" class="ghost hidden" type="button">Write starter server.py</button>
        </span>
      </label>
      <label id="server-target-row">Live address
        <input id="server-target" type="text" placeholder="https://example.com" spellcheck="false">
      </label>
      <label id="server-cookies-row" class="wide">Cookies file
        <input id="server-cookies" type="text" placeholder="/Users/you/cookies.json" spellcheck="false">
      </label>
      <label id="server-command-row" class="wide">Command
        <input id="server-command" type="text" placeholder="./start-server.sh {port}" spellcheck="false">
      </label>
      <label id="server-spa-row" class="check"><input id="server-spa" type="checkbox"> Clean URLs go back to the start file</label>
      <label id="server-readonly-row" class="check"><input id="server-readonly" type="checkbox"> Read-only forms (a submit is not sent)</label>
      <p id="server-code-note" class="hint wide hidden">Custom code runs one Python file in a sandbox on a local port. {{code_note}}</p>
    </div>
    <div class="row" style="margin-top:14px">
      <button id="server-check" class="ghost" type="button">Check this folder</button>
      <button id="server-save" class="primary" type="button">Add server</button>
      <button id="server-cancel" class="ghost hidden" type="button">Cancel edit</button>
    </div>
    <p id="server-check-result" class="hint"></p>
    <div id="server-live-offer" class="readonly-offer hidden">
      <p class="hint">Keep this page? <button id="server-save-live" class="ghost small-btn" type="button">Save what I see now</button> Uses Chrome and the cookies file (optional).</p>
      <p id="server-live-message" class="hint"></p>
      <div id="server-live-actions" class="row hidden">
        <button id="server-live-open" class="primary small-btn" type="button">Open copy</button>
        <button id="server-live-folder" class="ghost small-btn" type="button">Show in Finder</button>
      </div>
    </div>
    <p id="server-message" class="hint"></p>
    <input id="server-file" type="hidden">
    <input id="server-mode" type="hidden">
    <ul id="servers" class="recent"><li class="small" style="color:var(--muted)">No local servers yet.</li></ul>

    <details id="ai-box">
      <summary>AI fill (optional)</summary>
      <p class="hint">Off by default. AI only fills the fields of the template you selected. It cannot change the type, add a command, or skip a check.</p>
      <div class="grid">
        <label class="check wide"><input id="ai-enabled" type="checkbox"> Use AI to fill this form</label>
        <label>AI service
          <select id="ai-provider">
            <option value="local">On this Mac (Ollama)</option>
            <option value="cloud">Cloud (OpenAI-compatible)</option>
          </select>
        </label>
        <label>Address
          <input id="ai-base" type="text" placeholder="http://127.0.0.1:11434/v1" spellcheck="false">
        </label>
        <label>Model
          <input id="ai-model" type="text" placeholder="llama3.1" spellcheck="false">
        </label>
        <label>Key (cloud)
          <input id="ai-key" type="password" autocomplete="new-password" placeholder="Saved in the Keychain">
        </label>
      </div>
      <div class="row" style="margin-top:10px">
        <button id="ai-save" class="ghost" type="button">Save AI settings</button>
        <button id="ai-forget" class="ghost danger" type="button">Remove key</button>
      </div>
      <p id="ai-state" class="hint"></p>
      <label class="wide" style="margin-top:12px">What should AI fill?
        <textarea id="ai-prompt" rows="2" placeholder="For example: This is my game folder. Use index.html and any free port."></textarea>
      </label>
      <div class="row" style="margin-top:10px">
        <button id="ai-fill" class="ghost" type="button">Fill fields with AI</button>
        <button id="ai-apply" class="primary" type="button" disabled>Apply</button>
      </div>
      <pre id="ai-preview" class="log hidden" style="height:auto;max-height:220px"></pre>
      <p class="hint">The folder path and your note go to the AI service. The key is not sent anywhere except the AI address you set. AI is not needed; the form works alone.</p>
    </details>
  </section>

  <footer>
    {{app}} {{version}} · runs on this Mac only · <button id="quit" type="button">Quit {{app}}</button>
  </footer>
</div>

<script>
const TOKEN = {{token}};
const $ = (id) => document.getElementById(id);
let running = false;
let paused = false;
let timer = null;
let lastSeq = 0;
let lastStarted = null;
let lastResult = null;
let lastDiscovery = null;

function fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return Math.round(n) + " B";
  const units = ["KB", "MB", "GB", "TB"];
  let value = n / 1024, index = 0;
  while (value >= 1024 && index < units.length - 1) { value /= 1024; index++; }
  return value.toFixed(1) + " " + units[index];
}

function fmtTime(seconds) {
  seconds = Number(seconds) || 0;
  if (seconds < 60) return seconds.toFixed(1) + " s";
  const minutes = Math.floor(seconds / 60);
  return minutes + " min " + Math.round(seconds % 60) + " s";
}

async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: {"Content-Type": "application/json", "X-SiteGrab": TOKEN},
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  let data = {};
  try { data = await response.json(); } catch (err) { data = {}; }
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

function setState(text) { $("job-state").textContent = text; }

function setBusy(busy) {
  $("go").disabled = false;
  $("url").disabled = false;
  $("queue-add").disabled = false;
  $("stop").classList.toggle("hidden", !busy);
  $("stop").disabled = false;
  $("pause").classList.add("hidden");
  $("resume").classList.add("hidden");
}

function appendLogs(entries) {
  if (!entries || !entries.length) return;
  const log = $("log");
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  let added = false;
  for (const entry of entries) {
    if (entry.seq <= lastSeq) continue;
    lastSeq = entry.seq;
    const line = document.createElement("div");
    line.className = entry.level === "error" ? "err"
      : entry.level === "warn" ? "warn"
      : entry.level === "file" ? "file" : "";
    line.textContent = entry.time + "  " + entry.message;
    log.appendChild(line);
    added = true;
    while (log.childElementCount > 600) log.removeChild(log.firstChild);
  }
  if (added && atBottom) log.scrollTop = log.scrollHeight;
}

function renderQueue(items, status) {
  const card = $("queue-card");
  const list = $("queue-list");
  list.textContent = "";
  const queue = items || [];
  if (!queue.length) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  $("queue-count").textContent = queue.length === 1 ? "1 waiting" : queue.length + " waiting";
  queue.forEach((item) => {
    const row = document.createElement("li");
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = item.url;
    row.appendChild(name);
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = "Waiting";
    row.appendChild(badge);
    const actions = document.createElement("span");
    actions.className = "actions";
    const remove = document.createElement("button");
    remove.className = "ghost small-btn";
    remove.type = "button";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => removeQueued(item.id));
    actions.appendChild(remove);
    row.appendChild(actions);
    list.appendChild(row);
  });
  const idle = !status.running && !status.paused;
  $("queue-start").classList.toggle("hidden", !idle);
  $("queue-start").disabled = !idle;
  $("queue-clear").classList.toggle("hidden", !queue.length);
}

function applyStatus(status) {
  running = status.running;
  paused = !!status.paused;
  if (status.started && status.started !== lastStarted) {
    lastStarted = status.started;
    lastSeq = 0;
    $("log").textContent = "";
    $("result").classList.add("hidden");
  }
  const shownUrl = status.url || status.paused_url || "";
  if (shownUrl) {
    $("job").classList.remove("hidden");
    $("job-url").textContent = shownUrl;
  }
  const counts = status.counts || {};
  $("s-pages").textContent = counts.pages || 0;
  $("s-files").textContent = counts.files || 0;
  $("s-size").textContent = fmtBytes(counts.bytes);
  $("s-errors").textContent = counts.errors || 0;
  appendLogs(status.log);
  renderQueue(status.queue || [], status);
  if (status.running) {
    $("job").classList.remove("hidden");
    setBusy(true);
    if (status.pausing) {
      setState("Pausing…");
    } else if (status.stopping) {
      setState("Stopping…");
    } else {
      setState(status.action === "discover" ? "Finding pages…" : "Downloading…");
      if (status.action === "download") {
        $("pause").classList.remove("hidden");
        $("pause").disabled = false;
      }
    }
    $("bar").className = "bar";
    return;
  }
  if (status.paused) {
    $("job").classList.remove("hidden");
    setBusy(true);
    $("resume").classList.remove("hidden");
    $("resume").disabled = false;
    setState("Paused. Press Resume to continue.");
    $("bar").className = "bar paused";
    return;
  }
  if (status.discovery) {
    setBusy(false);
    showPicker(status.discovery);
  } else if (status.result) {
    finish(status.result);
  } else if (status.error) {
    setBusy(false);
    setState("Error: " + status.error);
    $("bar").className = "bar error";
  } else if ((status.queue || []).length) {
    setBusy(false);
    setState("Ready. Press Start queue.");
  } else if ($("job-state").textContent.indexOf("Ready. Press Start queue.") === 0) {
    setState("Ready.");
    $("bar").className = "bar";
  }
}

function missingText(count) {
  return count === 1 ? "1 link from an earlier run is still missing."
    : count + " links from an earlier run are still missing.";
}

function skipReport(result) {
  if (result && typeof result.skip_report === "string") return result.skip_report;
  const reasons = (result && result.skip_reasons) || {};
  const keys = Object.keys(reasons);
  let total = 0;
  const parts = [];
  if (keys.length) {
    keys.forEach((key) => {
      const count = Number(reasons[key]) || 0;
      if (count > 0) { total += count; parts.push(count + " " + key); }
    });
  } else {
    const robots = Number(result.robots_skipped) || 0;
    const browser = Number(result.skipped) || 0;
    if (robots > 0) { total += robots; parts.push(robots + " blocked by robots.txt"); }
    if (browser > 0) { total += browser; parts.push(browser + " blocked by a browser check"); }
  }
  return total > 0 ? "Skipped " + total + ": " + parts.join("; ") + "." : "Skipped 0.";
}

function finish(result) {
  lastResult = result;
  lastDiscovery = null;
  setBusy(false);
  $("picker").classList.add("hidden");
  const alreadySaved = !!result.already_saved;
  const ok = result.pages > 0 || result.files > 0 || alreadySaved;
  $("bar").className = ok ? "bar done" : "bar error";
  setState(alreadySaved ? "Up to date."
    : result.stopped ? "Stopped. Part of the site is saved."
    : ok ? "Download complete." : "No files were saved.");
  let savedText;
  if (alreadySaved) {
    savedText = "Up to date. Checked " + (result.unchanged || 0)
      + " files, and none changed. To download new copies, select "
      + "\"Replace files that are already saved\" and start again. "
      + "Use Open site to read the saved copy.";
  } else if (!result.files) {
    savedText = "No files were saved. Check the address and the log.";
  } else {
    const pages = result.pages === 1 ? "1 page" : result.pages + " pages";
    const files = result.files === 1 ? "1 file" : result.files + " files";
    savedText = result.pages > 0
      ? "Saved " + files + ", including " + pages + " (" + fmtBytes(result.bytes) + ") in " + fmtTime(result.seconds) + "."
      : "Saved " + files + " (" + fmtBytes(result.bytes) + ") in " + fmtTime(result.seconds) + ".";
  }
  const lines = [];
  if (alreadySaved) {
    lines.push(savedText);
    lines.push("Some features may still need the original website.");
  } else if (!result.files) {
    lines.push(savedText);
  } else {
    lines.push(result.stopped
      ? "Some features may still need the original website."
      : "Download complete. Some features may still need the original website.");
    lines.push(savedText);
  }
  const failed = Array.isArray(result.error_messages) ? result.error_messages : [];
  if (result.errors) {
    lines.push("");
    lines.push("Failed files (" + result.errors + "):");
    failed.slice(0, 6).forEach((message) => lines.push("  - " + message));
    const failedMore = result.errors - Math.min(6, failed.length);
    if (failedMore > 0) lines.push("  ... and " + failedMore + " more. See the log.");
  }
  if (result.missing) {
    lines.push("");
    lines.push(missingText(result.missing));
  }
  const skipped = Array.isArray(result.skipped_messages) ? result.skipped_messages : [];
  lines.push("");
  lines.push(skipReport(result));
  if (skipped.length) {
    skipped.slice(0, 6).forEach((message) => lines.push("  - " + message));
    const skippedTotal = Number(result.skipped_total) || skipped.length;
    const skippedMore = skippedTotal - Math.min(6, skipped.length);
    if (skippedMore > 0) lines.push("  ... and " + skippedMore + " more.");
  }
  if (ok) {
    const check = result.live_check || {};
    const live = Array.isArray(check.live_requests) ? check.live_requests : [];
    lines.push("");
    if (check.reason) lines.push("Folder check: " + check.reason);
    if (live.length) {
      lines.push("Possible live requests found by the folder check:");
      live.slice(0, 6).forEach((item) => lines.push("  - " + item));
    } else {
      lines.push("The folder check found no live requests in the saved files.");
    }
    lines.push(check.hint || "The folder check is a hint. It reads saved files only and cannot find every request that a script builds while it runs.");
  }
  $("result-text").textContent = lines.join("\n");
  $("open-site").disabled = !result.start_file;
  $("result").classList.remove("hidden");
  $("queue-message").textContent = "";
  loadRecent();
}

async function poll() {
  clearTimeout(timer);
  try {
    const status = await api("/api/status");
    applyStatus(status);
    if (status.running) timer = setTimeout(poll, 650);
  } catch (err) {
    setBusy(false);
    setState("Cannot reach the local SiteGrab server.");
  }
}

function startPolling() {
  clearTimeout(timer);
  poll();
}

async function loadRecent() {
  try {
    const data = await api("/api/recent");
    const list = $("recent");
    list.textContent = "";
    if (!data.sites.length) {
      const empty = document.createElement("li");
      empty.className = "small";
      empty.style.color = "var(--muted)";
      empty.textContent = "No downloads yet.";
      list.appendChild(empty);
      return;
    }
    data.sites.forEach((site) => {
      const row = document.createElement("li");

      const name = document.createElement("span");
      name.className = "name";
      name.textContent = site.name;
      row.appendChild(name);
      if (site.read_only) {
        const badge = document.createElement("span");
        badge.className = "badge";
        badge.textContent = "Read-only copy";
        row.appendChild(badge);
      }

      const date = document.createElement("span");
      date.className = "date";
      date.textContent = new Date(site.modified * 1000).toLocaleDateString(
        undefined, {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});

      row.appendChild(date);

      const size = document.createElement("span");
      size.className = "size";
      size.textContent = fmtBytes(site.size);
      row.appendChild(size);
      if (site.server_file) {
        const linked = document.createElement("span");
        linked.className = "badge";
        linked.textContent = "Server: " + (site.server_name || "saved");
        row.appendChild(linked);
      }

      const actions = document.createElement("span");
      actions.className = "actions";
      if (site.start_file || site.server_file) {
        const open = document.createElement("button");
        open.className = "ghost small-btn";
        open.type = "button";
        open.textContent = "Open";
        open.addEventListener("click", () => openSite(site.path, site.start_file));
        actions.appendChild(open);
      }
      const folder = document.createElement("button");
      folder.className = "ghost small-btn";
      folder.type = "button";
      folder.textContent = "Folder";
      folder.addEventListener("click", () => openPath(site.path));
      actions.appendChild(folder);
      const settings = document.createElement("button");
      settings.className = "ghost small-btn";
      settings.type = "button";
      settings.textContent = "Settings";
      settings.title = "Server settings for this saved site";
      settings.addEventListener("click", () => openSiteSettings(site));
      actions.appendChild(settings);
      const remove = document.createElement("button");
      remove.className = "ghost small-btn danger";
      remove.type = "button";
      remove.textContent = "Delete";
      remove.addEventListener("click", () => deleteSite(site.name, site.size, site.servers || []));
      actions.appendChild(remove);
      row.appendChild(actions);

      list.appendChild(row);
    });
  } catch (err) {
    /* the list is not important */
  }
}

async function deleteSite(name, size, servers) {
  const label = name || "this saved site";
  let items = servers || [];
  try {
    const recent = await api("/api/recent");
    const site = (recent.sites || []).find((item) => item.name === name);
    if (site) items = site.servers || [];
  } catch (err) {
    /* use the server list from the row */
  }
  const running = items.filter((item) => item.running);
  const stopped = items.filter((item) => !item.running);
  let text = "Delete \"" + label + "\" (" + fmtBytes(size) + ")?\n\n";
  const runningNames = running.map((item) => "\"" + (item.name || item.file) + "\"").join(", ");
  const stoppedNames = stopped.map((item) => "\"" + (item.name || item.file) + "\"").join(", ");
  if (running.length === 1) {
    text += "The server " + runningNames + " is running for this folder. "
      + "It stops before the folder is deleted. Its server file stays saved.\n\n";
  } else if (running.length > 1) {
    text += "These servers are running for this folder: " + runningNames + ". "
      + "They stop before the folder is deleted. Their server files stay saved.\n\n";
  }
  if (stopped.length === 1) {
    text += "The saved server " + stoppedNames + " uses this folder. "
      + "Its server file stays saved.\n\n";
  } else if (stopped.length > 1) {
    text += "These saved servers use this folder: " + stoppedNames + ". "
      + "Their server files stay saved.\n\n";
  }
  text += "This removes only this saved site's folder and its files. "
    + "It cannot be undone.";
  if (!confirm(text)) return;
  try {
    await api("/api/recent/delete", {
      name: name,
      stop_servers: running.map((item) => item.file)
    });
    await loadRecent();
    if (running.length) loadServers();
    if (settingsSite && settingsSite.name === name) clearSiteSettings();
  } catch (err) {
    alert(err.message);
  }
}

async function openPath(path) {
  try {
    await api("/api/open", {target: "path", path});
  } catch (err) {
    alert(err.message);
  }
}

async function openSite(siteDir, startFile) {
  try {
    await api("/api/open", {target: "site-path", path: siteDir,
      start: startFile || ""});
  } catch (err) {
    alert(err.message);
  }
}

function siteConnectionIsRelay(site) {
  return !!site && (site.connection === "relay" || site.relay === true);
}

function applySiteConnectionInfo(site, info) {
  if (!site || !info || !info.connection) return;
  const relay = info.connection === "relay" || info.relay === true;
  site.connection = relay ? "relay" : "saved";
  site.relay = relay;
}

function showSiteConnection(site, mode) {
  const row = $("server-connection-row");
  if (!row) return;
  if (!site) {
    row.classList.add("hidden");
    return;
  }
  const local = !mode || mode === "files" || mode === "relay";
  $("server-connection-choices").classList.toggle("hidden", !local);
  const note = $("server-connection-note");
  if (local) {
    note.textContent = "";
    note.classList.add("hidden");
  } else if (mode === "open") {
    note.textContent = "Live site only opens the live address, so it needs internet. The saved-files choice does not apply.";
    note.classList.remove("hidden");
  } else {
    note.textContent = "This server type does not use the saved-files connection choice.";
    note.classList.remove("hidden");
  }
  const relay = siteConnectionIsRelay(site);
  $("site-connection-saved").checked = !relay;
  $("site-connection-relay").checked = relay;
  row.classList.remove("hidden");
}

async function saveSiteConnection(relay) {
  if (!settingsSite) return;
  const previous = siteConnectionIsRelay(settingsSite);
  const siteName = settingsSite.name;
  try {
    const data = await api("/api/recent/connection", {
      name: siteName, connection: relay ? "relay" : "saved",
    });
    applySiteConnectionInfo(settingsSite, data.site || {});
    if (Array.isArray(data.servers)) renderServers(data);
    if (settingsSite.server_file) {
      const profile = (serverItems || []).find(
        (item) => item.file === settingsSite.server_file);
      if (profile) {
        editServer(profile, true);
        setSiteSettingsNote(settingsSite);
        populateSiteChoices(settingsSite, siteProfilesFor(settingsSite), profile.file);
      }
    }
    showSiteConnection(settingsSite, $("server-mode").value);
    if (siteConnectionIsRelay(settingsSite)) {
      showServerMessage("Connection for saved site \u201c" + settingsSite.name
        + "\u201d: Fill missing files from the live site. This needs internet.");
    } else {
      showServerMessage("Connection for saved site \u201c" + settingsSite.name
        + "\u201d: Use saved files. Saved scripts can still make their own network requests.");
    }
    loadRecent();
  } catch (err) {
    if (settingsSite) {
      settingsSite.connection = previous ? "relay" : "saved";
      settingsSite.relay = previous;
      showSiteConnection(settingsSite, $("server-mode").value);
    }
    showServerMessage(err.message, true);
  }
}

function setSiteSettingsNote(site) {
  const note = $("server-site-note");
  if (!note) return;
  if (site) {
    note.textContent = "Settings for saved site \u201c" + site.name
      + "\u201d. Open uses this server configuration. Standalone profiles stay in this list.";
    note.classList.remove("hidden");
  } else {
    note.textContent = "";
    note.classList.add("hidden");
  }
}

function clearSiteSettings() {
  settingsSite = null;
  setSiteSettingsNote(null);
  showSiteConnection(null);
  const row = $("server-site-choice-row");
  if (row) row.classList.add("hidden");
  const choice = $("server-site-choice");
  if (choice) choice.textContent = "";
  siteProfileChoices = [];
}

function siteFolderKey(path) {
  return String(path || "").replace(/\/+$/, "");
}

function populateSiteChoices(site, profiles, selectedFile) {
  const row = $("server-site-choice-row");
  const select = $("server-site-choice");
  siteProfileChoices = profiles || [];
  if (!site || siteProfileChoices.length < 2) {
    select.textContent = "";
    row.classList.add("hidden");
    return;
  }
  select.textContent = "";
  siteProfileChoices.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.file;
    option.textContent = (item.name || item.file)
      + (item.running ? " (Running)" : " (Saved)");
    select.appendChild(option);
  });
  select.value = selectedFile
    && siteProfileChoices.some((item) => item.file === selectedFile)
    ? selectedFile : siteProfileChoices[0].file;
  row.classList.remove("hidden");
}

function siteProfilesFor(site) {
  const path = siteFolderKey(site.path);
  return (serverItems || []).filter(
    (item) => item.folder && siteFolderKey(item.folder) === path);
}

async function openSiteSettings(site) {
  const card = $("server-card");
  if (card && card.scrollIntoView) card.scrollIntoView({block: "start"});
  let fresh = site;
  try {
    const recent = await api("/api/recent");
    const found = (recent.sites || []).find((item) => item.name === site.name);
    if (found) fresh = found;
    const data = await api("/api/servers");
    renderServers(data);
  } catch (err) {
    showServerMessage(err.message, true);
    return;
  }
  const profiles = siteProfilesFor(fresh);
  const profile = fresh.server_file
    ? (serverItems || []).find((item) => item.file === fresh.server_file) : null;
  if (profile) {
    settingsSite = fresh;
    editServer(profile, true);
    setSiteSettingsNote(fresh);
    showSiteConnection(fresh, profile.mode);
    populateSiteChoices(fresh, profiles, profile.file);
    showServerMessage("Settings for saved site \u201c" + fresh.name
      + "\u201d. Server: " + (profile.name || profile.file)
      + ". Press Save changes to keep changes, or Cancel edit to close.");
  } else {
    resetServerForm();
    settingsSite = fresh;
    setSiteSettingsNote(fresh);
    showSiteConnection(fresh, $("server-mode").value);
    populateSiteChoices(fresh, profiles, "");
    $("server-folder").value = fresh.path || "";
    $("server-name").value = fresh.name || "";
    showServerMessage("No server is saved for \u201c" + fresh.name
      + "\u201d. The folder check shows a likely setup. Press Add server to save it.");
    checkFolder();
  }
}

function formPayload() {
  return {
    url: $("url").value.trim(),
    depth: Number($("depth").value || 0),
    pages: Number($("pages").value || 500),
    threads: Number($("threads").value || 8),
    wait: Number($("wait").value || 0),
    external: $("external").checked,
    overwrite: $("overwrite").checked,
    sitemap: $("sitemap").checked,
    ignore_robots: $("ignore-robots").checked,
    user_agent: $("user-agent").value,
    render_js: $("render").checked,
    render_scroll: $("render-scroll").checked,
    cookies: $("cookies").value,
    include: $("include").value,
    exclude: $("exclude").value
  };
}

function resetJobView(url) {
  clearTimeout(timer);
  lastSeq = 0;
  lastResult = null;
  $("job").classList.remove("hidden");
  $("pause").classList.add("hidden");
  $("resume").classList.add("hidden");
  $("result").classList.add("hidden");
  $("log").textContent = "";
  $("bar").className = "bar";
  $("job-url").textContent = url;
  $("s-pages").textContent = "0";
  $("s-files").textContent = "0";
  $("s-size").textContent = "0 B";
  $("s-errors").textContent = "0";
}

function pickerInputs() {
  return Array.from(document.querySelectorAll("#picker-groups input.page-check"));
}

function updatePickerCount() {
  const inputs = pickerInputs();
  const total = inputs.length;
  const chosen = inputs.filter((input) => input.checked).length;
  document.querySelectorAll("#picker-groups input.section-check").forEach((box) => {
    const section = box.dataset.section || "";
    const items = inputs.filter((input) => input.dataset.section === section);
    const on = items.filter((input) => input.checked).length;
    box.checked = items.length > 0 && on === items.length;
    box.indeterminate = on > 0 && on < items.length;
  });
  $("picker-selected").textContent = total && chosen === total
    ? "All " + total + " selected" : chosen + " of " + total + " selected";
  $("picker-start").disabled = chosen === 0;
  $("picker-start").textContent = chosen === 0 ? "Download selected pages"
    : chosen === 1 ? "Download 1 page" : "Download " + chosen + " pages";
}

function setAllPages(checked) {
  pickerInputs().forEach((input) => { input.checked = checked; });
  updatePickerCount();
}

function showPicker(data) {
  lastDiscovery = data;
  const pages = (data && data.pages) || [];
  if (!pages.length) {
    $("picker").classList.add("hidden");
    setState((data && data.stopped) ? "Stopped."
      : "No pages were found. Check the address and the log.");
    $("bar").className = "bar error";
    return;
  }
  const groups = new Map();
  pages.forEach((page) => {
    const section = page.section || "/";
    if (!groups.has(section)) groups.set(section, []);
    groups.get(section).push(page);
  });
  const sections = Array.from(groups.keys()).sort((a, b) =>
    a === "/" ? -1 : b === "/" ? 1 : a.localeCompare(b));
  const list = $("picker-groups");
  list.textContent = "";
  const openByDefault = pages.length <= 60;
  sections.forEach((section) => {
    const items = groups.get(section);
    const group = document.createElement("div");
    group.className = "picker-group";
    const head = document.createElement("div");
    head.className = "picker-head";
    const sectionBox = document.createElement("input");
    sectionBox.type = "checkbox";
    sectionBox.className = "section-check";
    sectionBox.checked = true;
    sectionBox.dataset.section = section;
    sectionBox.title = "Select this section";
    sectionBox.setAttribute("aria-label",
      "Select section " + (section === "/" ? "top level" : section));
    sectionBox.addEventListener("change", () => {
      pickerInputs().forEach((input) => {
        if (input.dataset.section === section) input.checked = sectionBox.checked;
      });
      updatePickerCount();
    });
    const details = document.createElement("details");
    details.open = openByDefault;
    const summary = document.createElement("summary");
    const name = document.createElement("span");
    name.textContent = section === "/" ? "Top level" : section;
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = items.length === 1 ? "1 page" : items.length + " pages";
    summary.append(name, badge);
    details.appendChild(summary);
    const pageList = document.createElement("ul");
    pageList.className = "picker-pages";
    items.forEach((page) => {
      const li = document.createElement("li");
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.className = "page-check";
      input.checked = true;
      input.value = page.url;
      input.dataset.section = section;
      input.title = page.url;
      input.addEventListener("change", updatePickerCount);
      const text = document.createElement("span");
      text.textContent = page.path || page.url;
      label.append(input, text);
      li.appendChild(label);
      pageList.appendChild(li);
    });
    details.appendChild(pageList);
    head.append(sectionBox, details);
    group.appendChild(head);
    list.appendChild(group);
  });
  const countText = pages.length === 1 ? "1 page" : pages.length + " pages";
  $("picker-count").textContent = countText;
  let note = "Found " + countText + " from links and sitemaps. Uncheck pages or whole sections to leave them out.";
  if (data.note) note += " " + data.note;
  $("picker-note").textContent = note;
  $("picker-message").textContent = "";
  $("picker-message").style.color = "";
  $("picker").classList.remove("hidden");
  updatePickerCount();
  $("bar").className = "bar done";
  setState((data.stopped ? "Stopped. Found " : "Found ") + countText
    + ". Pick pages below.");
}

async function downloadSelected() {
  if (running || !lastDiscovery) return;
  const chosen = pickerInputs().filter((input) => input.checked)
    .map((input) => input.value);
  if (!chosen.length) {
    $("picker-message").textContent = "Pick at least one page.";
    $("picker-message").style.color = "var(--err)";
    return;
  }
  const url = lastDiscovery.url || $("url").value.trim();
  $("picker").classList.add("hidden");
  $("picker-message").textContent = "";
  $("picker-message").style.color = "";
  resetJobView(url);
  setState("Starting…");
  setBusy(true);
  try {
    const payload = formPayload();
    payload.url = url;
    payload.pages = Math.max(Number($("pages").value || 500), chosen.length);
    payload.selected_pages = chosen;
    await api("/api/start", payload);
    lastDiscovery = null;
    startPolling();
  } catch (err) {
    setBusy(false);
    setState("Error: " + err.message);
    $("bar").className = "bar error";
    $("picker").classList.remove("hidden");
    $("picker-message").textContent = err.message;
    $("picker-message").style.color = "var(--err)";
  }
}

async function addToQueue() {
  const url = $("url").value.trim();
  if (!url) { $("url").focus(); return; }
  const payload = formPayload();
  payload.url = url;
  try {
    const data = await api("/api/queue/add", payload);
    $("queue-message").textContent = data.started ? "" : "Added to queue: " + url;
    $("queue-message").style.color = "";
    if (data.started) {
      lastDiscovery = null;
      $("picker").classList.add("hidden");
      resetJobView(url);
      setState("Starting…");
    }
    startPolling();
  } catch (err) {
    $("queue-message").textContent = err.message;
    $("queue-message").style.color = "var(--err)";
  }
}

$("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (running || paused) {
    await addToQueue();
    return;
  }
  const url = $("url").value.trim();
  if (!url) { $("url").focus(); return; }
  lastDiscovery = null;
  $("picker").classList.add("hidden");
  resetJobView(url);
  setState("Finding pages…");
  setBusy(true);
  try {
    await api("/api/discover", formPayload());
    startPolling();
  } catch (err) {
    setBusy(false);
    setState("Error: " + err.message);
    $("bar").className = "bar error";
  }
});

$("picker-start").addEventListener("click", downloadSelected);
$("picker-all").addEventListener("click", () => setAllPages(true));
$("picker-none").addEventListener("click", () => setAllPages(false));
$("picker-cancel").addEventListener("click", async () => {
  $("picker").classList.add("hidden");
  lastDiscovery = null;
  setState("Ready.");
  $("bar").className = "bar";
  try { await api("/api/discover/cancel", {}); } catch (err) { /* old list is hidden */ }
  startPolling();
});

$("queue-add").addEventListener("click", addToQueue);

$("queue-start").addEventListener("click", async () => {
  $("queue-start").disabled = true;
  $("queue-message").textContent = "";
  try {
    const data = await api("/api/queue/start", {});
    lastDiscovery = null;
    $("picker").classList.add("hidden");
    if (data.url) resetJobView(data.url);
    setState("Starting…");
    startPolling();
  } catch (err) {
    $("queue-message").textContent = err.message;
    $("queue-message").style.color = "var(--err)";
    $("queue-start").disabled = false;
  }
});

$("queue-clear").addEventListener("click", async () => {
  if (!confirm("Clear all waiting addresses from the queue?")) return;
  try {
    await api("/api/queue/clear", {});
    $("queue-message").textContent = "Queue cleared.";
    $("queue-message").style.color = "";
    startPolling();
  } catch (err) {
    $("queue-message").textContent = err.message;
    $("queue-message").style.color = "var(--err)";
  }
});

async function removeQueued(id) {
  try {
    await api("/api/queue/remove", {id});
    startPolling();
  } catch (err) {
    $("queue-message").textContent = err.message;
    $("queue-message").style.color = "var(--err)";
  }
}

$("pause").addEventListener("click", async () => {
  $("pause").disabled = true;
  $("queue-message").textContent = "";
  setState("Pausing…");
  try {
    await api("/api/pause", {});
    startPolling();
  } catch (err) {
    setState("Error: " + err.message);
    $("pause").disabled = false;
  }
});

$("resume").addEventListener("click", async () => {
  $("resume").disabled = true;
  $("queue-message").textContent = "";
  try {
    const data = await api("/api/resume", {});
    if (data.url) resetJobView(data.url);
    setState("Starting…");
    startPolling();
  } catch (err) {
    setState("Error: " + err.message);
    $("resume").disabled = false;
  }
});

$("stop").addEventListener("click", async () => {
  $("stop").disabled = true;
  $("queue-message").textContent = "";
  setState("Stopping…");
  try {
    await api("/api/stop", {});
    startPolling();
  } catch (err) {
    setState("Error: " + err.message);
  }
});

$("open-site").addEventListener("click", async () => {
  try { await api("/api/open", {target: "site"}); }
  catch (err) { alert(err.message); }
});

$("open-folder").addEventListener("click", async () => {
  try { await api("/api/open", {target: "folder"}); } catch (err) { alert(err.message); }
});

$("copy-path").addEventListener("click", async () => {
  if (!lastResult) return;
  try {
    await navigator.clipboard.writeText(lastResult.site_dir);
    $("copy-path").textContent = "Copied";
    setTimeout(() => { $("copy-path").textContent = "Copy folder path"; }, 1200);
  } catch (err) {
    alert(lastResult.site_dir);
  }
});

$("pick").addEventListener("click", async () => {
  $("pick").disabled = true;
  try {
    const data = await api("/api/folder", {});
    if (data.path) $("out").textContent = data.path;
  } catch (err) {
    alert(err.message);
  }
  $("pick").disabled = false;
});

$("refresh").addEventListener("click", loadRecent);

$("quit").addEventListener("click", async () => {
  if (!confirm("Quit SiteGrab? This page stops working.")) return;
  try { await api("/api/quit", {}); } catch (err) { /* leaving anyway */ }
  running = false;
  clearTimeout(timer);
  document.querySelector(".wrap").innerHTML =
    '<header class="head"><div class="logo">↓</div><div>' +
    '<h1>SiteGrab is closed</h1>' +
    '<p class="tagline">You can close this browser tab.</p></div></header>';
});

let serverTemplates = {};
let serverReady = false;
let serverItems = [];
let siteProfileChoices = [];
let settingsSite = null;
let appliedTemplateId = "";
let lastLikely = "";
let lastLiveCopy = null;
let aiProposal = null;

function showServerMessage(text, error) {
  const el = $("server-message");
  el.textContent = text || "";
  el.style.color = error ? "var(--err)" : "";
}

function showCheckResult(text, error) {
  const el = $("server-check-result");
  el.textContent = text || "";
  el.style.color = error ? "var(--err)" : "";
}

function showLiveOffer(yes) {
  $("server-live-offer").classList.toggle("hidden", !yes);
  if (!yes) {
    $("server-live-message").textContent = "";
    $("server-live-message").style.color = "";
    $("server-live-actions").classList.add("hidden");
    lastLiveCopy = null;
  }
}

async function saveLiveCopy(target, cookies) {
  const url = String(target || "").trim();
  if (!url) {
    showServerMessage("Enter the live address first.", true);
    return;
  }
  $("server-save-live").disabled = true;
  const offerVisible = !$("server-live-offer").classList.contains("hidden");
  $("server-live-message").textContent = "Saving what you see now in Chrome…";
  $("server-live-message").style.color = "";
  $("server-live-actions").classList.add("hidden");
  showServerMessage("Saving what you see now in Chrome…");
  try {
    const data = await api("/api/servers/save-live", {
      target: url, cookies: String(cookies || "").trim(),
    });
    lastLiveCopy = data;
    const summary = "Saved a read-only copy in " + data.site_dir
      + ". Links and forms do not work."
      + (data.errors ? " Some files did not save." : "");
    $("server-live-message").textContent = summary;
    $("server-live-message").style.color = "";
    $("server-live-actions").classList.remove("hidden");
    showServerMessage(offerVisible ? "" : summary);
    loadRecent();
  } catch (err) {
    $("server-live-message").textContent = err.message;
    $("server-live-message").style.color = "var(--err)";
    showServerMessage(offerVisible ? "" : err.message, true);
  }
  $("server-save-live").disabled = false;
}

function showServerField(id, yes) {
  $(id).classList.toggle("hidden", !yes);
}

function updateServerFields() {
  const mode = $("server-mode").value;
  const viewer = mode === "files" || mode === "relay";
  showServerField("server-folder-row", mode !== "open");
  showServerField("server-port-row", mode !== "open");
  showServerField("server-start-row", viewer || mode === "code");
  showServerField("server-starter", mode === "code");
  showServerField("server-target-row", mode === "relay" || mode === "open");
  showServerField("server-cookies-row", mode === "relay" || mode === "open");
  $("server-cookies-row").title = mode === "open"
    ? "Optional. Used by Save what I see now." : "";
  showServerField("server-command-row", mode === "command");
  showServerField("server-spa-row", viewer);
  showServerField("server-readonly-row", viewer);
  showServerField("server-code-note", mode === "code");
  $("server-folder-label").firstChild.nodeValue =
    mode === "command" ? "Folder to run in" : "Folder to serve";
  $("server-start-row").firstChild.nodeValue =
    mode === "code" ? "Python file" : "Start file";
  $("server-start").placeholder = mode === "code" ? "server.py" : "index.html";
  $("server-target-row").title = mode === "relay"
    ? "Optional. Empty uses the saved site's own address." : "";
  if (settingsSite) showSiteConnection(settingsSite, mode);
}

function applyTemplate(id, keepFolderAndName) {
  const template = serverTemplates[id];
  if (!template) return;
  const folder = $("server-folder").value;
  const name = $("server-name").value.trim();
  const cookiesValue = $("server-cookies").value.trim();
  const editingFile = $("server-file").value;
  const previous = serverTemplates[appliedTemplateId];
  const autoName = !name || (previous && name === previous.title);
  const f = template.fields || {};
  $("server-template").value = id;
  $("server-mode").value = template.mode;
  $("server-file").value = editingFile;
  $("server-name").value = (keepFolderAndName && !autoName)
    ? name : (template.title || "");
  $("server-folder").value = keepFolderAndName ? folder : "";
  $("server-port").value = f.port !== undefined ? f.port : "0";
  $("server-start").value = f.start || "";
  $("server-spa").checked = f.spa === "yes";
  $("server-readonly").checked = f.read_only === "yes";
  $("server-target").value = f.target || "";
  const allowsCookies = template.mode === "relay" || template.mode === "open";
  $("server-cookies").value = (keepFolderAndName && allowsCookies && cookiesValue)
    ? cookiesValue : (allowsCookies ? (f.cookies || "") : "");
  $("server-command").value = f.command || "";
  $("server-template-desc").textContent = template.description || "";
  appliedTemplateId = id;
  if (editingFile) {
    $("server-save").textContent = "Save changes";
    $("server-cancel").classList.remove("hidden");
  } else {
    $("server-save").textContent = "Add server";
    $("server-cancel").classList.add("hidden");
  }
  aiProposal = null;
  $("ai-apply").disabled = true;
  updateServerFields();
}

function markLikely(id) {
  lastLikely = id || "";
  for (const option of $("server-template").options) {
    const template = serverTemplates[option.value];
    const title = template ? template.title : option.value;
    option.textContent = title + (option.value === lastLikely ? " — Likely" : "");
  }
}

function serverFields() {
  return {
    file: $("server-file").value,
    name: $("server-name").value,
    template: $("server-template").value,
    mode: $("server-mode").value,
    folder: $("server-folder").value,
    port: $("server-port").value,
    start: $("server-start").value,
    spa: $("server-spa").checked ? "yes" : "no",
    read_only: $("server-readonly").checked ? "yes" : "no",
    cookies: $("server-cookies").value,
    target: $("server-target").value,
    command: $("server-command").value
  };
}

function resetServerForm() {
  clearSiteSettings();
  $("server-file").value = "";
  $("server-save").textContent = "Add server";
  $("server-cancel").classList.add("hidden");
  applyTemplate($("server-template").value || "files", false);
  showCheckResult("");
  showLiveOffer(false);
  showServerMessage("");
}

function editServer(item, keepSite) {
  if (!keepSite) clearSiteSettings();
  let templateId = item.template;
  if (!serverTemplates[templateId]) {
    templateId = Object.keys(serverTemplates).find(
      (key) => serverTemplates[key].mode === item.mode) || "files";
  }
  $("server-file").value = item.file || "";
  $("server-template").value = templateId;
  appliedTemplateId = templateId;
  $("server-mode").value = item.mode || (serverTemplates[templateId] || {}).mode || "files";
  $("server-name").value = item.name || "";
  $("server-folder").value = item.folder || "";
  $("server-port").value = item.profile_port !== undefined ? item.profile_port : (item.port || 0);
  $("server-start").value = item.start || "";
  $("server-spa").checked = item.spa === true;
  $("server-readonly").checked = item.read_only === true;
  $("server-target").value = item.target || "";
  $("server-cookies").value = item.cookies || "";
  $("server-command").value = item.command || "";
  $("server-template-desc").textContent =
    (serverTemplates[templateId] || {}).description || "";
  $("server-save").textContent = "Save changes";
  $("server-cancel").classList.remove("hidden");
  updateServerFields();
  showLiveOffer(item.mode === "open");
  $("server-name").focus();
  showServerMessage("Editing " + (item.name || item.file) + ".");
}

async function saveServer() {
  $("server-save").disabled = true;
  const payload = serverFields();
  if (settingsSite) payload.site = settingsSite.name;
  try {
    const data = await api("/api/servers/save", payload);
    const saved = data.saved || {};
    renderServers(data);
    $("server-file").value = "";
    $("server-save").textContent = "Add server";
    $("server-cancel").classList.add("hidden");
    const savedSite = data.site || {};
    if (settingsSite) {
      settingsSite.server_file = savedSite.server_file || "";
      settingsSite.server_name = savedSite.server_name || "";
      applySiteConnectionInfo(settingsSite, savedSite);
      showSiteConnection(settingsSite, $("server-mode").value);
      if (savedSite.linked) {
        setSiteSettingsNote(settingsSite);
        populateSiteChoices(settingsSite, siteProfilesFor(settingsSite),
          settingsSite.server_file);
        showServerMessage("Saved " + (saved.name || "server")
          + ". Open for saved site \u201c" + settingsSite.name
          + "\u201d uses this server.");
      } else {
        showServerMessage("Saved " + (saved.name || "server")
          + ". Its folder is not this saved site's folder, so Open for \u201c"
          + settingsSite.name + "\u201d still uses the previous setup.");
      }
      loadRecent();
    } else {
      showServerMessage("Saved " + (saved.name || "server") + ".");
      loadRecent();
    }
  } catch (err) {
    showServerMessage(err.message, true);
  }
  $("server-save").disabled = false;
}

async function checkFolder() {
  const folder = $("server-folder").value.trim();
  if (!folder) {
    showCheckResult("Choose a folder first.", true);
    return;
  }
  const editingFile = $("server-file").value;
  $("server-check").disabled = true;
  showCheckResult("Checking the folder…");
  if (!editingFile && !settingsSite) showServerMessage("");
  try {
    const data = await api("/api/servers/check", {
      folder: folder, template: $("server-template").value
    });
    const template = serverTemplates[data.template];
    if (template) {
      applyTemplate(data.template, true);
      if (!$("server-name").value.trim()) $("server-name").value = template.title;
    }
    $("server-start").value = data.start || "";
    $("server-target").value = data.target || "";
    updateServerFields();
    markLikely(data.template);
    const title = template ? template.title : data.template;
    const live = Array.isArray(data.live_requests) ? data.live_requests : [];
    let checkText = "Hint: likely " + title + ". " + data.reason + " " + (data.network || "");
    if (live.length) {
      checkText += "\nPossible live requests: " + live.slice(0, 4).join("; ") + ".";
    }
    if (data.hint) checkText += "\n" + data.hint;
    showCheckResult(checkText);
    showLiveOffer(!!(data.needs_live || data.template === "live-only"));
    if (data.read_only) $("server-readonly").checked = true;
  } catch (err) {
    showCheckResult(err.message, true);
  }
  $("server-check").disabled = false;
}

async function writeStarter() {
  const folder = $("server-folder").value.trim();
  if (!folder) {
    showServerMessage("Choose a folder first.", true);
    return;
  }
  $("server-starter").disabled = true;
  try {
    const data = await api("/api/servers/starter", {folder});
    $("server-start").value = data.start || "server.py";
    if (data.created) {
      const next = $("server-file").value ? "Save changes" : "Add server";
      showServerMessage("Wrote server.py in the folder. Press " + next + ", then Start.");
    } else {
      showServerMessage("server.py is already in the folder. Nothing was changed.");
    }
  } catch (err) {
    showServerMessage(err.message, true);
  }
  $("server-starter").disabled = false;
}

async function startServer(file) {
  showServerMessage("Starting…");
  try {
    const data = await api("/api/servers/start", {file});
    renderServers(data);
    const started = data.server || {};
    if (started.kind === "open") {
      showServerMessage("Opened the live site.");
    } else if (started.warning) {
      showServerMessage("Started. " + started.warning
        + " The server runs, but pages that need the live site will not work without it.");
    } else {
      showServerMessage("Started. Press Open to view it.");
    }
  } catch (err) {
    showServerMessage(err.message, true);
  }
}

async function stopServer(file) {
  showServerMessage("Stopping…");
  try {
    const data = await api("/api/servers/stop", {file});
    renderServers(data);
    showServerMessage("Stopped.");
  } catch (err) {
    showServerMessage(err.message, true);
  }
}

async function openServer(file) {
  try {
    await api("/api/servers/open", {file});
  } catch (err) {
    showServerMessage(err.message, true);
  }
}

async function deleteServer(file, name) {
  if (!confirm("Remove " + (name || "this server") + "? The folder is not touched. A running server stops.")) return;
  try {
    const data = await api("/api/servers/delete", {file});
    renderServers(data);
    showServerMessage("Removed.");
    loadRecent();
  } catch (err) {
    showServerMessage(err.message, true);
  }
}

function renderServerList(items) {
  const list = $("servers");
  list.textContent = "";
  if (!items.length) {
    const empty = document.createElement("li");
    empty.className = "small";
    empty.style.color = "var(--muted)";
    empty.textContent = "No local servers yet.";
    list.appendChild(empty);
    return;
  }
  for (const item of items) {
    const row = document.createElement("li");
    const main = document.createElement("div");
    main.style.flex = "1";
    main.style.minWidth = "210px";

    const top = document.createElement("div");
    top.className = "row";
    top.style.alignItems = "center";
    top.style.gap = "7px";
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = item.name || item.file;
    const template = serverTemplates[item.template];
    const type = document.createElement("span");
    type.className = "badge";
    type.textContent = template ? template.title : (item.mode || "server");
    const state = document.createElement("span");
    state.className = "badge" + (item.running ? " on" : "");
    state.textContent = item.running ? "Running" : "Stopped";
    top.append(name, type, state);
    main.appendChild(top);

    const detail = document.createElement("div");
    detail.className = "server-url";
    if (item.error) {
      const error = document.createElement("div");
      error.className = "error-text";
      error.textContent = item.error;
      detail.appendChild(error);
    } else if (item.running && item.url) {
      if (item.kind === "command") {
        detail.textContent = "Port " + item.port + " — connect to 127.0.0.1:" + item.port;
      } else {
        const link = document.createElement("a");
        link.href = item.url;
        link.target = "_blank";
        link.rel = "noopener";
        link.textContent = item.url;
        detail.appendChild(link);
      }
    } else {
      detail.textContent = item.mode === "open"
        ? (item.target || "No live address")
        : (item.folder || "");
    }
    main.appendChild(detail);

    if (item.running && (item.kind === "command" || item.kind === "code") && item.log) {
      const logBox = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = "Log";
      const pre = document.createElement("pre");
      pre.className = "server-log";
      pre.textContent = item.log;
      logBox.append(summary, pre);
      main.appendChild(logBox);
    }
    row.appendChild(main);

    const actions = document.createElement("span");
    actions.className = "actions";
    if (item.running) {
      const stop = document.createElement("button");
      stop.className = "ghost small-btn";
      stop.type = "button";
      stop.textContent = "Stop";
      stop.addEventListener("click", () => stopServer(item.file));
      actions.appendChild(stop);
      if (item.kind !== "command" && item.url) {
        const open = document.createElement("button");
        open.className = "primary small-btn";
        open.type = "button";
        open.textContent = "Open";
        open.addEventListener("click", () => openServer(item.file));
        actions.appendChild(open);
      }
    } else {
      const start = document.createElement("button");
      start.className = "primary small-btn";
      start.type = "button";
      start.textContent = item.mode === "open" ? "Open live site" : "Start";
      start.disabled = !!item.error;
      start.addEventListener("click", () => startServer(item.file));
      actions.appendChild(start);
    }
    if (item.mode === "open" && item.target) {
      const saveCopy = document.createElement("button");
      saveCopy.className = "ghost small-btn";
      saveCopy.type = "button";
      saveCopy.textContent = "Save what I see now";
      saveCopy.addEventListener("click", () => saveLiveCopy(item.target, item.cookies || ""));
      actions.appendChild(saveCopy);
    }
    const edit = document.createElement("button");
    edit.className = "ghost small-btn";
    edit.type = "button";
    edit.textContent = "Edit";
    edit.addEventListener("click", () => editServer(item));
    actions.appendChild(edit);
    const remove = document.createElement("button");
    remove.className = "ghost small-btn danger";
    remove.type = "button";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => deleteServer(item.file, item.name));
    actions.appendChild(remove);
    row.appendChild(actions);
    list.appendChild(row);
  }
}

function renderServers(data) {
  serverTemplates = {};
  (data.templates || []).forEach((item) => { serverTemplates[item.id] = item; });
  const select = $("server-template");
  const selected = select.value;
  select.textContent = "";
  (data.templates || []).forEach((item) => {
    const option = document.createElement("option");
    option.value = item.id;
    option.textContent = item.title;
    select.appendChild(option);
  });
  if (selected && serverTemplates[selected]) select.value = selected;
  if (!select.value) select.value = "files";
  if (!serverReady) {
    serverReady = true;
    applyTemplate(select.value, false);
  } else if (select.value) {
    const template = serverTemplates[select.value];
    $("server-template-desc").textContent = template ? template.description : "";
    updateServerFields();
  }
  if (lastLikely) markLikely(lastLikely);
  serverItems = data.servers || [];
  renderServerList(serverItems);
}

async function loadServers() {
  try {
    const data = await api("/api/servers");
    renderServers(data);
  } catch (err) {
    showServerMessage("Cannot load local servers: " + err.message, true);
  }
}

async function pickServerFolder() {
  $("server-pick").disabled = true;
  try {
    const data = await api("/api/servers/folder", {});
    if (data.path) $("server-folder").value = data.path;
  } catch (err) {
    showServerMessage(err.message, true);
  }
  $("server-pick").disabled = false;
}

async function loadAI() {
  try {
    const data = await api("/api/ai/settings");
    const settings = data.settings || {};
    $("ai-enabled").checked = !!settings.enabled;
    $("ai-provider").value = settings.provider === "cloud" ? "cloud" : "local";
    $("ai-base").value = settings.base_url || "";
    $("ai-model").value = settings.model || "";
    $("ai-key").value = "";
    $("ai-key").placeholder = settings.key_set
      ? "Key saved. Leave empty to keep it." : "Paste key for cloud";
    $("ai-fill").disabled = !settings.enabled;
    let text;
    if (!settings.enabled) {
      text = "AI is off. The form works alone.";
    } else if (settings.provider === "cloud" && !settings.key_set) {
      text = "AI is on, but no key is saved. Add a key, then press Save AI settings.";
    } else {
      text = "AI is on with " + (settings.provider === "cloud" ? "a cloud service" : "Ollama on this Mac") + ".";
    }
    $("ai-state").textContent = text;
  } catch (err) {
    $("ai-state").textContent = "Cannot read the AI settings: " + err.message;
  }
}

async function saveAI() {
  $("ai-save").disabled = true;
  const payload = {
    enabled: $("ai-enabled").checked,
    provider: $("ai-provider").value,
    base_url: $("ai-base").value,
    model: $("ai-model").value
  };
  const key = $("ai-key").value.trim();
  if (key) payload.key = key;
  try {
    const data = await api("/api/ai/settings", payload);
    const settings = data.settings || {};
    $("ai-key").value = "";
    $("ai-key").placeholder = settings.key_set
      ? "Key saved. Leave empty to keep it." : "Paste key for cloud";
    $("ai-fill").disabled = !settings.enabled;
    $("ai-state").textContent = settings.enabled
      ? "Saved. AI can fill the form when you ask it."
      : "Saved. AI is off.";
  } catch (err) {
    $("ai-state").textContent = err.message;
  }
  $("ai-save").disabled = false;
}

async function forgetAI() {
  if (!confirm("Remove the AI key from the Keychain?")) return;
  try {
    await api("/api/ai/settings", {forget_key: true});
    $("ai-state").textContent = "Key removed. AI stays off until you add a key and turn it on.";
    loadAI();
  } catch (err) {
    $("ai-state").textContent = err.message;
  }
}

async function fillAI() {
  const template = $("server-template").value;
  if (!template) {
    $("ai-state").textContent = "Choose a template first.";
    return;
  }
  $("ai-fill").disabled = true;
  $("ai-apply").disabled = true;
  $("ai-state").textContent = "Asking the AI…";
  try {
    const data = await api("/api/ai/fill", {
      template: template,
      fields: serverFields(),
      prompt: $("ai-prompt").value
    });
    aiProposal = data.fields || {};
    $("ai-preview").textContent = JSON.stringify(
      {fields: aiProposal, note: data.note || ""}, null, 2);
    $("ai-preview").classList.remove("hidden");
    const count = Object.keys(aiProposal).length;
    $("ai-apply").textContent = count ? "Apply " + count + " field(s)" : "Apply";
    $("ai-apply").disabled = count === 0;
    $("ai-state").textContent = data.note
      ? "AI note: " + data.note + " Check the fields, then press Apply."
      : "Check the fields, then press Apply.";
  } catch (err) {
    $("ai-state").textContent = err.message;
  }
  $("ai-fill").disabled = !$("ai-enabled").checked;
}

function applyAI() {
  const fields = aiProposal || {};
  if (typeof fields.name === "string") $("server-name").value = fields.name;
  if (fields.port !== undefined) $("server-port").value = fields.port;
  if (typeof fields.target === "string") $("server-target").value = fields.target;
  if (typeof fields.start === "string") $("server-start").value = fields.start;
  if (fields.spa !== undefined) $("server-spa").checked = !!fields.spa;
  if (fields.read_only !== undefined) $("server-readonly").checked = !!fields.read_only;
  $("ai-preview").classList.add("hidden");
  $("ai-apply").disabled = true;
  $("ai-state").textContent = "Applied. Check the fields, then press Add server.";
}

$("server-template").addEventListener("change", () => {
  applyTemplate($("server-template").value, true);
  showLiveOffer(false);
});
$("server-save-live").addEventListener("click", () => {
  saveLiveCopy($("server-target").value, $("server-cookies").value);
});
$("server-live-open").addEventListener("click", async () => {
  if (!lastLiveCopy) return;
  try {
    await api("/api/open", {target: "site-path", path: lastLiveCopy.site_dir,
      start: lastLiveCopy.start_file || ""});
  } catch (err) { showServerMessage(err.message, true); }
});
$("server-live-folder").addEventListener("click", async () => {
  if (!lastLiveCopy) return;
  try {
    await api("/api/open", {target: "path", path: lastLiveCopy.site_dir});
  } catch (err) { showServerMessage(err.message, true); }
});
$("server-refresh").addEventListener("click", loadServers);
$("server-pick").addEventListener("click", pickServerFolder);
$("server-check").addEventListener("click", checkFolder);
$("server-starter").addEventListener("click", writeStarter);
$("server-save").addEventListener("click", saveServer);
$("server-cancel").addEventListener("click", resetServerForm);
$("site-connection-saved").addEventListener("change", () => {
  if ($("site-connection-saved").checked) saveSiteConnection(false);
});
$("site-connection-relay").addEventListener("change", () => {
  if ($("site-connection-relay").checked) saveSiteConnection(true);
});
$("server-site-choice").addEventListener("change", async () => {
  const select = $("server-site-choice");
  const file = select.value;
  if (!settingsSite || !file) return;
  const current = (serverItems || []).find((item) => item.file === file)
    || siteProfileChoices.find((item) => item.file === file);
  if (!current) return;
  select.disabled = true;
  try {
    const data = await api("/api/servers/select", {
      site: settingsSite.name, file,
    });
    renderServers(data);
    const updated = (serverItems || []).find((item) => item.file === file) || current;
    settingsSite.server_file = file;
    settingsSite.server_name = updated.name || file;
    applySiteConnectionInfo(settingsSite, data.site || {});
    editServer(updated, true);
    setSiteSettingsNote(settingsSite);
    showSiteConnection(settingsSite, updated.mode);
    populateSiteChoices(settingsSite, siteProfilesFor(settingsSite), file);
    showServerMessage("Open for saved site \u201c" + settingsSite.name
      + "\u201d uses " + (updated.name || file)
      + ". Press Save changes to edit this configuration.");
    loadRecent();
  } catch (err) {
    showServerMessage(err.message, true);
  }
  select.disabled = false;
});
$("ai-enabled").addEventListener("change", () => {
  $("ai-fill").disabled = !$("ai-enabled").checked;
});
$("ai-save").addEventListener("click", saveAI);
$("ai-forget").addEventListener("click", forgetAI);
$("ai-fill").addEventListener("click", fillAI);
$("ai-apply").addEventListener("click", applyAI);

$("url").value = {{prefill}};
$("url").focus();
loadRecent();
loadServers();
loadAI();
poll();
</script>
</body>
</html>
"""
