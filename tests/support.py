"""Shared output helper for the SiteGrab test groups."""

from __future__ import annotations


def check(name, ok, detail=""):
    if ok:
        print("  ok   %s" % name)
        return True
    print("  FAIL %s%s" % (name, " — " + detail if detail else ""))
    return False
