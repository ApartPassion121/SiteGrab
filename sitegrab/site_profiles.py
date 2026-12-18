"""Saved-site marker settings, profile selection, and server start connection.

The site marker file keeps the connection choice and the selected server
profile. This module provides marker helpers, the selection rule, and the
connection choice for starting a server. The local web interface decides
when to start a server.
"""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager

from . import paths

_MARKER_LOCK = threading.RLock()


@contextmanager
def marker_lock():
    """Hold the lock that keeps one marker read-and-write together."""
    with _MARKER_LOCK:
        yield


class SiteProfilePolicy:
    """The selection rule when several server profiles match a saved site."""

    def __init__(self, site_dir, servers):
        self.site_dir = os.fspath(site_dir)
        selected = site_server_file(self.site_dir)
        self.chosen = servers.profile_for_folder(self.site_dir, selected)
        self.exact = servers.matching_profiles(self.site_dir)
        chosen_selected = bool(self.chosen and selected
                               and self.chosen.get("file") == selected)
        self.ambiguous = len(self.exact) > 1 and not chosen_selected
        if self.ambiguous:
            self.chosen = None

    def _selection_error(self, tail):
        return ValueError("Several server profiles use this folder. " + tail)

    def require_change(self, label):
        """Return the chosen profile, or stop a site setting change."""
        if self.ambiguous:
            raise self._selection_error(
                "Choose one under Advanced before changing the %s." % label)
        return self.chosen

    def require_open(self):
        """Return the chosen profile, or stop opening the saved site."""
        if self.ambiguous:
            raise self._selection_error(
                "Open Settings for this site and choose one.")
        return self.chosen

    def block_save(self, payload):
        """Stop a server save that would change this ambiguous site."""
        if not self.ambiguous:
            return
        requested_file = os.path.basename(
            str(payload.get("file") or "").strip())
        exact_files = {item.get("file") for item in self.exact}
        if (same_folder(payload.get("folder"), self.site_dir)
                or (requested_file and requested_file in exact_files)):
            raise self._selection_error(
                "Choose one under Advanced before saving changes to this site.")


def site_marker(site_dir):
    """Read the saved site's marker file, or {} if it is missing or bad."""
    try:
        with open(os.path.join(os.fspath(site_dir), paths.MARKER_NAME),
                  encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_site_marker(site_dir, marker):
    """Write the saved site's marker file."""
    with marker_lock():
        paths.write_site_marker(os.fspath(site_dir), marker)


def write_download_marker(site_dir, marker):
    """Write a finished download marker and keep the saved site settings."""
    with marker_lock():
        old = site_marker(site_dir)
        merged = dict(marker)
        merged.update(paths.marker_settings(old))
        write_site_marker(site_dir, merged)
        return merged


def site_server_file(site_dir):
    """The server profile file selected for this saved site."""
    return str(site_marker(site_dir).get("server") or "").strip()


def same_folder(folder_text, site_dir):
    """True when both paths point to the same folder."""
    text = str(folder_text or "").strip()
    if not text or not site_dir:
        return False
    try:
        return (os.path.realpath(os.path.expanduser(text))
                == os.path.realpath(site_dir))
    except (OSError, TypeError, ValueError):
        return False


def is_saved_site(path):
    """A folder SiteGrab saved: it has a marker or a start page."""
    path = os.fspath(path)
    if os.path.isfile(os.path.join(path, paths.MARKER_NAME)):
        return True
    return any(os.path.isfile(os.path.join(path, name))
               for name in ("index.html", "index.htm"))


def saved_site_folder(folder):
    """The absolute path when this is an existing saved site, or ""."""
    text = str(folder or "").strip()
    if not text:
        return ""
    path = os.path.abspath(os.path.expanduser(text))
    if not os.path.isdir(path) or not is_saved_site(path):
        return ""
    return path


def set_site_server_file(site_dir, file_name):
    """Save the selected server profile file for this saved site."""
    with marker_lock():
        marker = site_marker(site_dir)
        marker["server"] = str(file_name or "").strip()
        write_site_marker(site_dir, marker)


def site_connection_choice(marker):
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


def _connection_from_marker(marker, profile=None):
    choice = site_connection_choice(marker)
    if choice:
        return choice
    if profile and profile.get("mode") == "relay":
        return "relay"
    return "saved"


def site_connection(site_dir, profile=None):
    """Return "relay" or "saved" for this saved site."""
    return _connection_from_marker(site_marker(site_dir), profile)


def server_start_connection(file_name, profile):
    """The saved-site relay setting for starting a server, or None.

    True means relay, False means saved files, and None means the saved-site
    choice does not govern this start.
    """
    if profile.get("mode") not in ("files", "relay"):
        return None
    folder = saved_site_folder(profile.get("folder"))
    if not folder:
        return None
    marker = site_marker(folder)
    selected = str(marker.get("server") or "").strip()
    if selected and selected != file_name:
        return None
    return _connection_from_marker(marker, profile) == "relay"


def set_site_connection(site_dir, connection):
    """Save the connection choice in the saved site's marker file."""
    with marker_lock():
        marker = site_marker(site_dir)
        marker["connection"] = "relay" if connection == "relay" else "saved"
        marker.pop("relay", None)
        write_site_marker(site_dir, marker)
