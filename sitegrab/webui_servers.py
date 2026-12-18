"""Local server profile actions for the local web interface."""

from __future__ import annotations

import os

from . import code_runner, livecopy, servers, site_profiles
from .webui_sites import site_file_rel, site_start_rel


class ServerActions:
    """Local server profile actions that use the saved-site settings."""

    def pick_server_folder(self):
        folder = self._choose_path("Choose a folder for a local server")
        return {"path": folder or None}

    def servers_status(self):
        return self.servers.status()

    def _save_site_dirs(self, payload, site_dir):
        """Saved sites a server save can change, from site, folder or file."""
        found = []
        root = os.path.realpath(self.out_root)

        def add(folder):
            if not folder:
                return
            try:
                real = os.path.realpath(os.path.expanduser(str(folder)))
                if os.path.commonpath([root, real]) != root:
                    return
            except ValueError:
                return
            if not os.path.isdir(real) or not site_profiles.is_saved_site(real):
                return
            if real not in found:
                found.append(real)

        add(site_dir)
        add(payload.get("folder"))
        file_name = os.path.basename(str(payload.get("file") or "").strip())
        if file_name:
            try:
                existing = self.servers.profile(file_name)
            except ValueError:
                existing = {}
            add(existing.get("folder"))
        return found

    def save_server(self, payload):
        with self._site_state_lock():
            site_name = str(payload.get("site") or "").strip()
            site_dir = self._saved_site_dir(site_name) if site_name else ""
            for target in self._save_site_dirs(payload, site_dir):
                self._site_profile_policy(target).block_save(payload)
            saved = self.servers.save(payload)
            linked = False
            if site_dir:
                if site_profiles.same_folder(saved.get("folder"), site_dir):
                    site_profiles.set_site_server_file(
                        site_dir, saved.get("file") or "")
                    linked = True
                    if saved.get("mode") in ("files", "relay"):
                        marker = site_profiles.site_marker(site_dir)
                        if not site_profiles.site_connection_choice(marker):
                            site_profiles.set_site_connection(
                                site_dir,
                                "relay" if saved.get("mode") == "relay" else "saved")
                        start_rel = site_file_rel(site_dir, saved.get("start"))
                        if start_rel:
                            marker = site_profiles.site_marker(site_dir)
                            marker["start"] = start_rel
                            marker["preferred_start"] = start_rel
                            site_profiles.write_site_marker(site_dir, marker)
            result = self.servers.status()
            result["saved"] = saved
            if site_dir:
                if linked:
                    chosen = saved
                else:
                    chosen = self._site_profile_policy(site_dir).chosen or {}
                connection = site_profiles.site_connection(site_dir, chosen)
                result["site"] = {
                    "name": site_name,
                    "linked": linked,
                    "server_file": chosen.get("file") or "",
                    "server_name": chosen.get("name") or chosen.get("file") or "",
                    "start": site_start_rel(
                        site_dir, site_profiles.site_marker(site_dir), chosen),
                    "connection": connection,
                    "relay": connection == "relay",
                }
            return result

    def select_site_server(self, payload):
        with self._site_state_lock():
            site_name = str(payload.get("site") or "").strip()
            site_dir = self._saved_site_dir(site_name)
            file_name = os.path.basename(str(payload.get("file") or "").strip())
            profile = self.servers.profile(file_name)
            if not site_profiles.same_folder(profile.get("folder"), site_dir):
                raise ValueError("That server does not use this saved site's folder.")
            site_profiles.set_site_server_file(site_dir, file_name)
            if profile.get("mode") in ("files", "relay"):
                if not site_profiles.site_connection_choice(
                        site_profiles.site_marker(site_dir)):
                    site_profiles.set_site_connection(
                        site_dir,
                        "relay" if profile.get("mode") == "relay" else "saved")
                start_rel = site_file_rel(site_dir, profile.get("start"))
                if start_rel:
                    marker = site_profiles.site_marker(site_dir)
                    marker["start"] = start_rel
                    marker["preferred_start"] = start_rel
                    site_profiles.write_site_marker(site_dir, marker)
            result = self.servers.status()
            connection = site_profiles.site_connection(site_dir, profile)
            result["site"] = {
                "name": site_name,
                "linked": True,
                "server_file": file_name,
                "server_name": profile.get("name") or file_name,
                "start": site_start_rel(
                    site_dir, site_profiles.site_marker(site_dir), profile),
                "connection": connection,
                "relay": connection == "relay",
            }
            return result

    def _server_relay_choice(self, file_name, profile):
        """The saved site's connection choice for its linked server profile."""
        if profile.get("mode") not in ("files", "relay"):
            return None
        folder = str(profile.get("folder") or "").strip()
        if not folder:
            return None
        folder = os.path.abspath(os.path.expanduser(folder))
        if not os.path.isdir(folder) or not site_profiles.is_saved_site(folder):
            return None
        selected = site_profiles.site_server_file(folder)
        if selected and selected != file_name:
            return None
        choice = site_profiles.site_connection_choice(
            site_profiles.site_marker(folder))
        return (choice == "relay") if choice else None

    def start_server(self, payload):
        file_name = str(payload.get("file") or "")
        with self._site_state_lock():
            profile = self.servers.profile(file_name)
            relay = self._server_relay_choice(file_name, profile)
        result = self.servers.start(file_name, relay=relay)
        status = self.servers.status()
        status["server"] = result
        return status

    def stop_server(self, payload):
        self.servers.stop(str(payload.get("file") or ""))
        return self.servers.status()

    def delete_server(self, payload):
        file_name = str(payload.get("file") or "")
        self.servers.stop(file_name)
        with self._site_state_lock():
            self.servers.delete(file_name)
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

    def write_server_starter(self, payload):
        folder = str(payload.get("folder") or "").strip()
        if not folder:
            raise ValueError("Choose a folder first.")
        path, created = code_runner.write_starter_server(folder)
        return {"path": path, "created": created,
                "start": code_runner.STARTER_NAME}
