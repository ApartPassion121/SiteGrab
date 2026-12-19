"""Saved-site state and actions for the local web interface."""

from __future__ import annotations

import os
import re
import shutil
from contextlib import contextmanager

from . import changes, paths, search, servers, site_profiles
from .engine import normalize_url
from .openers import open_folder
from .serve import stop_viewer
from .webui_fields import number, patterns, selected_pages


def site_file_rel(site_dir, value):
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


def site_start_rel(site_dir, marker, profile=None):
    """The one start page used by Overview, Opening and Open."""
    if profile and profile.get("mode") in ("files", "relay"):
        selected = site_file_rel(site_dir, profile.get("start"))
        if selected:
            return selected
    marker = marker if isinstance(marker, dict) else {}
    for key in ("preferred_start", "start"):
        selected = site_file_rel(site_dir, marker.get(key))
        if selected:
            return selected
    for name in ("index.html", "index.htm"):
        if os.path.isfile(os.path.join(site_dir, name)):
            return name
    return ""


def start_choices(site_dir):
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


def site_update_settings(values, url=""):
    """Check and normalize the settings used for the next site update."""
    data = values if isinstance(values, dict) else {}
    depth = number(data.get("depth"), 0, 30, 5)
    pages = number(data.get("pages"), 1, 200000, 500)
    render_js = bool(data.get("render_js", True))
    render_scroll = bool(data.get("render_scroll", False)) and render_js
    include = str(data.get("include") or "")
    exclude = str(data.get("exclude") or "")
    for pattern in patterns(include) + patterns(exclude):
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
        selected = list(selected_pages({"selected_pages": raw_pages}, url))
    return {
        "depth": depth,
        "pages": pages,
        "render_js": render_js,
        "render_scroll": render_scroll,
        "include": include.strip(),
        "exclude": exclude.strip(),
        "selected_pages": selected,
    }


def folder_size(path):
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


class SavedSiteActions:
    """Saved-site state, settings and the server profiles linked to it."""

    def _site_profile_policy(self, site_dir):
        """The one rule for the server profile that controls a saved site."""
        return site_profiles.SiteProfilePolicy(site_dir, self.servers)

    @contextmanager
    def _site_state_lock(self):
        """Hold the app, server and marker locks for one check-and-write.

        Always take the app lock, then the server lock, then the marker lock.
        """
        with self.lock:
            with self.servers.lock:
                with site_profiles.marker_lock():
                    yield

    def recent(self):
        items = []
        try:
            entries = list(os.scandir(self.out_root))
        except OSError:
            entries = []
        for entry in entries:
            if not entry.is_dir(follow_symlinks=False) or entry.name.startswith("."):
                continue
            if not site_profiles.is_saved_site(entry.path):
                continue
            try:
                modified = entry.stat().st_mtime
            except OSError:
                modified = 0
            start_file = os.path.join(entry.path, "index.html")
            read_only = False
            marker = site_profiles.site_marker(entry.path)
            if marker:
                read_only = marker.get("read_only") is True
            policy = self._site_profile_policy(entry.path)
            chosen = policy.chosen
            exact = policy.exact
            ambiguous = policy.ambiguous
            start_rel = site_start_rel(entry.path, marker, chosen)
            start_file = (os.path.join(entry.path, *start_rel.split("/"))
                          if start_rel else "")
            server_items = [
                {"file": item.get("file") or "",
                 "name": item.get("name") or item.get("file") or "",
                 "running": bool(item.get("running"))}
                for item in self.servers.using_folder(entry.path)
            ]
            connection = site_profiles.site_connection(entry.path, chosen)
            url = str(marker.get("url") or "").strip()
            try:
                update_values = site_update_settings(marker.get("update"), url)
            except ValueError:
                update_values = site_update_settings({}, url)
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
                "start_choices": start_choices(entry.path),
                "read_only": read_only,
                "size": folder_size(entry.path),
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
                "snapshots": changes.site_state(entry.path),
            })
        items.sort(key=lambda item: item["modified"], reverse=True)
        return {"sites": items, "out_root": self.out_root}

    def set_site_connection(self, payload):
        with self._site_state_lock():
            site_name = str(payload.get("name") or payload.get("site") or "").strip()
            site_dir = self._saved_site_dir(site_name)
            chosen = self._site_profile_policy(site_dir).require_change("connection")
            value = payload.get("connection")
            if (value is None and "relay" in payload
                    and not isinstance(payload.get("relay"), str)):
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
                has_address = bool(str(site_profiles.site_marker(site_dir).get("url") or "").strip())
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
            site_profiles.set_site_connection(site_dir, connection)
            result = self.servers.status()
            current = site_profiles.site_connection(site_dir, chosen)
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
        with self._site_state_lock():
            name = str(payload.get("name") or "").strip()
            site_dir = self._saved_site_dir(name)
            chosen = self._site_profile_policy(site_dir).require_change("start page")
            rel = site_file_rel(site_dir, payload.get("start"))
            if not rel:
                raise ValueError("Choose a saved page in this site.")
            if chosen and chosen.get("mode") in ("files", "relay"):
                self.servers.save(servers.profile_values(chosen, start=rel))
            marker = site_profiles.site_marker(site_dir)
            marker["start"] = rel
            marker["preferred_start"] = rel
            site_profiles.write_site_marker(site_dir, marker)
        return {"ok": True, "site": self._recent_site(name)}

    def save_site_update(self, payload):
        """Keep the settings used by the next Update for one saved site."""
        with self._site_state_lock():
            name = str(payload.get("name") or payload.get("site") or "").strip()
            site_dir = self._saved_site_dir(name)
            marker = site_profiles.site_marker(site_dir)
            values = payload.get("update")
            if not isinstance(values, dict):
                values = {key: payload.get(key) for key in (
                    "depth", "pages", "render_js", "render_scroll", "include",
                    "exclude", "selected_pages") if key in payload}
            url = str(marker.get("url") or "").strip()
            update_values = site_update_settings(values, url)
            marker["update"] = update_values
            site_profiles.write_site_marker(site_dir, marker)
        return {"ok": True, "update": update_values,
                "site": self._recent_site(name)}

    def update_site(self, payload):
        """Start or queue an update with the saved next-update settings."""
        name = str(payload.get("name") or payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(name)
        marker = site_profiles.site_marker(site_dir)
        address = str(payload.get("url") or marker.get("url") or "").strip()
        if not address:
            raise ValueError("This saved site has no original address. "
                             "Save it again to update it.")
        url = normalize_url(address)
        saved = marker.get("update") if isinstance(marker.get("update"), dict) else {}
        merged = site_update_settings(saved or {}, url)
        for key in ("depth", "pages", "render_js", "render_scroll",
                    "include", "exclude", "selected_pages"):
            if key not in saved and key in payload:
                merged[key] = payload.get(key)
        merged = site_update_settings(merged, url)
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
        with self._site_state_lock():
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
            if not site_profiles.is_saved_site(real):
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
            freed = folder_size(real)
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
            search.forget_site_cache(real)
        return {"ok": True, "name": name, "freed": freed,
                "stopped_servers": stopped}

    def _site_busy_updating(self, site_dir):
        """True while this saved site is the folder a running update writes."""
        with self.lock:
            crawler = self.crawler
            running = self.running
        if not running or crawler is None:
            return False
        try:
            return (os.path.realpath(crawler.site_dir)
                    == os.path.realpath(site_dir))
        except (OSError, TypeError, ValueError):
            return False

    def snapshot_report(self, payload):
        """Compare two saved snapshot dates for one saved site."""
        name = str(payload.get("name") or payload.get("site") or "").strip()
        site_dir = self._saved_site_dir(name)
        from_id = str(payload.get("from") or "").strip()
        to_id = str(payload.get("to") or "").strip()
        report = changes.compare_site(site_dir, from_id, to_id, detailed=True)
        return {"ok": True, "site": name, "report": report}

    def toggle_site_snapshots(self, payload):
        """Turn text snapshots on or off for one saved site."""
        name = str(payload.get("name") or payload.get("site") or "").strip()
        enabled = payload.get("enabled")
        if isinstance(enabled, str):
            value = enabled.strip().lower()
            if value in ("1", "true", "yes", "on"):
                enabled = True
            elif value in ("0", "false", "no", "off"):
                enabled = False
            else:
                enabled = None
        if not isinstance(enabled, bool):
            raise ValueError("Choose whether to keep text snapshots for this site.")
        with self._site_state_lock():
            site_dir = self._saved_site_dir(name)
            if self._site_busy_updating(site_dir):
                raise ValueError("Wait for this site's update to finish before "
                                 "changing its snapshots.")
            changes.set_enabled(site_dir, bool(enabled))
            captured = False
            if enabled:
                marker = site_profiles.site_marker(site_dir)
                result = changes.capture_site(site_dir,
                                              url=str(marker.get("url") or ""))
                captured = bool(result.get("saved"))
            state = changes.site_state(site_dir)
        return {"ok": True, "enabled": bool(enabled), "captured": captured,
                "snapshots": state, "site": self._recent_site(name)}

    def delete_site_snapshots(self, payload):
        """Delete all text snapshots and reports for one saved site."""
        name = str(payload.get("name") or payload.get("site") or "").strip()
        with self._site_state_lock():
            site_dir = self._saved_site_dir(name)
            if self._site_busy_updating(site_dir):
                raise ValueError("Wait for this site's update to finish before "
                                 "deleting its snapshots.")
            removed = changes.delete_snapshots(site_dir)
            state = changes.site_state(site_dir)
        return {"ok": True, "freed": removed.get("freed", 0),
                "deleted": removed.get("deleted", 0), "snapshots": state,
                "site": self._recent_site(name)}

    def search_library(self, payload):
        """Search every saved page in every saved site."""
        query = str((payload or {}).get("query") or "")
        return search.library_search(self.out_root, query)

    def rebuild_library_index(self, payload=None):
        """Rebuild the page index for every saved site."""
        with self.lock:
            running = self.running
        if running:
            raise ValueError("Wait for the download to finish before "
                             "rebuilding the search index.")
        result = search.rebuild_library_index(self.out_root)
        result["ok"] = True
        return result

    def open_library_page(self, payload):
        """Open one saved page from a library search result."""
        payload = payload if isinstance(payload, dict) else {}
        name = str(payload.get("site") or payload.get("name") or "").strip()
        site_dir = self._saved_site_dir(name)
        rel = site_file_rel(site_dir, payload.get("page"))
        if not rel:
            raise ValueError("That saved page is no longer on disk.")
        target = os.path.join(site_dir, *rel.split("/"))
        return self._open_site(site_dir, target, specific=True)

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
        if not os.path.isdir(real) or not site_profiles.is_saved_site(real):
            raise ValueError("That folder is not a saved site.")
        return real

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

    def _open_site(self, site_dir, start_file="", specific=False):
        with self._site_state_lock():
            folder = os.path.realpath(os.path.expanduser(str(site_dir or "")))
            profile = None
            if folder and os.path.isdir(folder):
                profile = self._site_profile_policy(folder).require_open()
            connection = site_profiles.site_connection(folder, profile)
            relay = connection == "relay"
            if profile is not None:
                if not self._path_allowed(folder):
                    raise ValueError("That folder is outside the download folder.")
                file_name = str(profile.get("file") or "")
                if not file_name:
                    raise ValueError("That server is not in the list.")
        if profile is None:
            return self._open_viewer(site_dir, start_file, relay=relay)
        if specific and start_file and profile.get("mode") == "open":
            return self._open_viewer(site_dir, start_file, relay=False)
        with self.lock:
            if profile.get("mode") in ("files", "relay"):
                started = self.servers.start(file_name, relay=relay)
            else:
                started = self.servers.start(file_name)
            if started.get("kind") == "open":
                return {"ok": True, "url": started.get("url") or "",
                        "server": file_name}
            opened = None
            if specific and start_file and profile.get("mode") in (
                    "files", "relay", "command", "code"):
                target = os.path.realpath(os.path.expanduser(str(start_file)))
                page_rel = ""
                if self._path_allowed(target) and os.path.isfile(target):
                    try:
                        rel = os.path.relpath(target, folder).replace(os.sep, "/")
                    except ValueError:
                        rel = ""
                    if rel and rel != ".." and not rel.startswith("../"):
                        page_rel = rel
                port = started.get("port")
                if page_rel and port:
                    page_url = servers.site_url(folder, target, port)
                    if not servers.open_url(page_url):
                        raise ValueError("Could not open the browser.")
                    return {"ok": True, "url": page_url, "server": file_name}
            else:
                opened = self.servers.open(file_name)
        if opened is None:
            return self._open_viewer(site_dir, start_file, relay=False)
        return {"ok": True, "url": opened.get("url") or "",
                "server": file_name}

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
