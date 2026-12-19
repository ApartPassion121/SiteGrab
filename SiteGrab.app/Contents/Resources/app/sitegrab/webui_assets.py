"""The browser page assets, one file for each responsibility.

``page.html`` holds the markup, ``style.css`` holds the look, and the script
files under ``ui/`` hold the browser logic in clear groups. The Mac app and
the release ZIP carry copies of this folder. The release check compares every
copy with these source files.
"""

from __future__ import annotations

import re
from pathlib import Path

UI_DIR = Path(__file__).resolve().parent / "ui"
SCRIPT_FILES = (
    "app_core.js",
    "app_recent.js",
    "app_search.js",
    "app_changes.js",
    "app_picker.js",
    "app_servers.js",
    "app_ai.js",
    "app_events.js",
)
_PLACEHOLDER = re.compile(r"\{\{(style|script)\}\}")


def _read(name):
    return (UI_DIR / name).read_text(encoding="utf-8")


STYLE = _read("style.css")
SCRIPT = "".join(_read(name) for name in SCRIPT_FILES)
PARTS = {
    "{{style}}": STYLE,
    "{{script}}": SCRIPT,
}
PAGE = _PLACEHOLDER.sub(lambda match: PARTS[match.group(0)], _read("page.html"))
