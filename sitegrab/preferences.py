"""App-wide preferences shared by all saved sites.

The file lives next to the other SiteGrab settings in ``~/.sitegrab``. It
never holds cookies, keys or saved site contents. Values are checked here so
one bad value cannot stop the interface from loading.
"""

from __future__ import annotations

import json
import os
import tempfile

SETTINGS_PATH = os.path.join(os.path.expanduser("~"), ".sitegrab", "settings.json")

DEFAULT_DOWNLOAD_OPTIONS = {
    "depth": 5,
    "pages": 500,
    "threads": 8,
    "wait": 0.0,
    "external": False,
    "overwrite": False,
    "sitemap": True,
    "ignore_robots": False,
    "render_js": True,
    "render_scroll": False,
    "user_agent": "",
    "cookies": "",
    "include": "",
    "exclude": "",
}

THEMES = ("system", "light", "dark")
TEXT_SIZES = ("small", "medium", "large")
BROWSERS = ("system", "chrome")


def defaults():
    """A fresh copy of every default preference."""
    return {
        "default_folder": "",
        "download_options": dict(DEFAULT_DOWNLOAD_OPTIONS),
        "appearance": {"theme": "system", "text_size": "medium"},
        "default_browser": "system",
        "chrome_path": "",
    }


DEFAULT_SETTINGS = defaults()


def _truth(value):
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "yes", "true", "on")


def _int(value, low, high, default):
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


def _text(value, limit):
    return str(value if value is not None else "").replace("\x00", "").strip()[:limit]


def _options(value, base=None):
    result = dict(base or DEFAULT_DOWNLOAD_OPTIONS)
    data = value if isinstance(value, dict) else {}
    if "depth" in data:
        result["depth"] = _int(data.get("depth"), 0, 30, 5)
    if "pages" in data:
        result["pages"] = _int(data.get("pages"), 1, 200000, 500)
    if "threads" in data:
        result["threads"] = _int(data.get("threads"), 1, 8, 8)
    if "wait" in data:
        result["wait"] = _float(data.get("wait"), 0.0, 30.0, 0.0)
    for key in ("external", "overwrite", "sitemap", "ignore_robots",
                "render_js", "render_scroll"):
        if key in data:
            result[key] = _truth(data.get(key))
    if not result["render_js"]:
        result["render_scroll"] = False
    for key, limit in (("user_agent", 500), ("cookies", 2000),
                       ("include", 50000), ("exclude", 50000)):
        if key in data:
            result[key] = _text(data.get(key), limit)
    return result


def _appearance(value, base=None):
    result = dict(base or DEFAULT_SETTINGS["appearance"])
    data = value if isinstance(value, dict) else {}
    theme = _text(data.get("theme"), 20).lower()
    if theme in THEMES:
        result["theme"] = theme
    size = _text(data.get("text_size"), 20).lower()
    if size in TEXT_SIZES:
        result["text_size"] = size
    return result


def load(path=SETTINGS_PATH):
    """Read the preferences and fill in defaults for missing values."""
    data = {}
    try:
        with open(os.path.abspath(os.path.expanduser(path)), encoding="utf-8") as handle:
            raw = json.load(handle)
        if isinstance(raw, dict):
            data = raw
    except (OSError, ValueError):
        data = {}
    settings = defaults()
    folder = _text(data.get("default_folder"), 2000)
    if folder:
        settings["default_folder"] = os.path.abspath(os.path.expanduser(folder))
    settings["download_options"] = _options(data.get("download_options"))
    settings["appearance"] = _appearance(data.get("appearance"))
    browser = _text(data.get("default_browser"), 20).lower()
    if browser in BROWSERS:
        settings["default_browser"] = browser
    chrome = _text(data.get("chrome_path"), 2000)
    if chrome:
        settings["chrome_path"] = os.path.abspath(os.path.expanduser(chrome))
    return settings


def _write(settings, path):
    path = os.path.abspath(os.path.expanduser(path))
    folder = os.path.dirname(path)
    temp = ""
    try:
        os.makedirs(folder, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix="settings-", suffix=".json", dir=folder,
                                    text=True)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(settings, handle, indent=1)
        os.replace(temp, path)
        temp = ""
    except OSError as exc:
        raise ValueError("Cannot save the settings: %s" % exc) from exc
    finally:
        if temp:
            try:
                os.unlink(temp)
            except OSError:
                pass


def save(values, path=SETTINGS_PATH):
    """Save changed preferences and return the checked result."""
    if not isinstance(values, dict):
        raise ValueError("The settings are missing.")
    result = load(path)
    if "default_folder" in values:
        folder = _text(values.get("default_folder"), 2000)
        if folder:
            folder = os.path.abspath(os.path.expanduser(folder))
            if not os.path.isdir(folder):
                raise ValueError("The default download folder does not exist.")
            result["default_folder"] = folder
        else:
            result["default_folder"] = ""
    if "download_options" in values:
        if not isinstance(values.get("download_options"), dict):
            raise ValueError("The download options are missing.")
        result["download_options"] = _options(values["download_options"],
                                              result["download_options"])
    if "appearance" in values:
        if not isinstance(values.get("appearance"), dict):
            raise ValueError("The appearance settings are missing.")
        result["appearance"] = _appearance(values["appearance"],
                                            result["appearance"])
    if "default_browser" in values:
        browser = _text(values.get("default_browser"), 20).lower()
        if browser not in BROWSERS:
            raise ValueError("Choose the system browser or Google Chrome.")
        result["default_browser"] = browser
    if "chrome_path" in values:
        chrome = _text(values.get("chrome_path"), 2000)
        result["chrome_path"] = (os.path.abspath(os.path.expanduser(chrome))
                                 if chrome else "")
    _write(result, path)
    return result


def reset(path=SETTINGS_PATH):
    """Restore the app-wide preferences. Saved sites stay untouched."""
    settings = defaults()
    _write(settings, path)
    return settings
