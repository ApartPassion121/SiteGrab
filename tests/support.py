"""Shared output and fixture helpers for the SiteGrab test groups."""

from __future__ import annotations


def check(name, ok, detail=""):
    if ok:
        print("  ok   %s" % name)
        return True
    print("  FAIL %s%s" % (name, " — " + detail if detail else ""))
    return False


class Results:
    """Print check results and keep failed check names."""

    def __init__(self, check):
        self._check = check
        self.failures = []

    def expect(self, name, ok, detail="", failure=None):
        if not self._check(name, ok, detail):
            self.failures.append(failure or name)

    def match(self, name, actual, expected, failure=None):
        detail = ("" if actual == expected
                  else "got %r, expected %r" % (actual, expected))
        self.expect(name, actual == expected, detail[:320], failure)


def attempt(action):
    try:
        action()
    except ValueError as exc:
        return str(exc)
    return ""


def profile_fields(folder, name="", start="index.html", **overrides):
    """Form values for one server profile that uses a saved site folder."""
    values = {
        "name": name, "template": "files", "mode": "files",
        "folder": str(folder), "port": "0", "start": start,
        "spa": "no", "read_only": "no", "cookies": "", "target": "",
        "command": "", "file": "",
    }
    values.update(overrides)
    return values


def site_item(app, name):
    items = app.recent().get("sites") or []
    return next((item for item in items if item.get("name") == name), {})


def server_item(app, file_name):
    items = app.servers_status().get("servers") or []
    return next((item for item in items if item.get("file") == file_name), {})
