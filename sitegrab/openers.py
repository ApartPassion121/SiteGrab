"""Open local pages and folders on macOS, Windows and Linux."""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser


def open_url(url):
    """Open a local web address in the default browser."""
    try:
        return bool(webbrowser.open(url))
    except (webbrowser.Error, OSError):
        return False


def folder_command(path, platform=None):
    """Return the command for a folder, or None for the Windows shell."""
    platform = platform or sys.platform
    if platform == "darwin":
        return ["open", path]
    if platform.startswith("win"):
        return None
    return ["xdg-open", path]


def open_folder(path):
    """Open a folder in the platform file manager."""
    command = folder_command(path)
    if command is None:
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return False
        return True
    try:
        subprocess.Popen(command)
    except OSError:
        return False
    return True
