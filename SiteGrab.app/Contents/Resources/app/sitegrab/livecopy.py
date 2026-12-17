"""Save one live page as a read-only copy with Chrome."""

from __future__ import annotations

import os
import shutil
import tempfile
import time

from . import paths, render
from .engine import Crawler, Options, normalize_url


def _unique_folder(out_root, base):
    candidate = os.path.join(out_root, base)
    counter = 2
    while os.path.exists(candidate):
        candidate = os.path.join(out_root, "%s-%d" % (base, counter))
        counter += 1
    return candidate


def save_readonly_copy(url, out_root, cookies_file="", browser="", scroll=True,
                       timeout=30.0, wait=1.0):
    """Open one live page in Chrome and save its readable content inertly.

    The copy goes into a new ``<site>-readonly`` folder under out_root. It
    holds one page and the files that page loaded. Links and forms do not
    work. The cookies file is used in Chrome only and is not copied.
    """
    url = normalize_url(str(url or ""))
    out_root = os.path.abspath(os.path.expanduser(str(out_root or "")))
    try:
        os.makedirs(out_root, exist_ok=True)
    except OSError as exc:
        raise ValueError("Cannot make the downloads folder: %s" % exc) from exc
    cookies = str(cookies_file or "").strip()
    if cookies:
        cookies = os.path.abspath(os.path.expanduser(cookies))
        if not os.path.isfile(cookies):
            raise ValueError("Cookies file is not there: %s." % cookies)
    if not render.find_browser(browser):
        raise ValueError("Save what I see now needs Google Chrome. "
                         "Install Google Chrome, or set the browser path.")
    logs = []

    def on_event(event):
        logs.append(event)

    try:
        temp_parent = tempfile.mkdtemp(prefix=".sitegrab-livecopy-", dir=out_root)
    except OSError as exc:
        raise ValueError("Cannot write in the downloads folder: %s" % exc) from exc
    final_dir = _unique_folder(out_root, paths.site_key(url) + "-readonly")
    temp_site = ""
    try:
        options = Options(
            out_root=temp_parent,
            depth=0,
            max_pages=1,
            threads=1,
            overwrite=True,
            external=True,
            robots=False,
            sitemap=False,
            render_js=True,
            render_scroll=bool(scroll),
            render_timeout=timeout,
            render_wait=wait,
            cookies_file=cookies,
            browser=browser,
            readonly_copy=True,
            pick_pages=(url,),
        )
        try:
            result = Crawler(url, options, on_event=on_event).run()
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("Could not save the page: %s" % exc) from exc
        temp_site = os.path.abspath(result.site_dir)
        if (result.pages < 1 or not result.start_file
                or not os.path.isfile(result.start_file)):
            errors = [str(event.get("message") or "") for event in logs
                      if event.get("type") == "log"
                      and event.get("level") == "error"
                      and event.get("message")]
            detail = errors[-1] if errors else (
                result.error_messages[0] if result.error_messages
                else "Chrome did not load the page.")
            raise ValueError("Could not save the page: %s" % detail)
        start_rel = os.path.relpath(result.start_file, temp_site).replace(os.sep, "/")
        os.replace(temp_site, final_dir)
        start_file = os.path.join(final_dir, *start_rel.split("/"))
        return {
            "ok": True,
            "site_dir": final_dir,
            "start_file": start_file,
            "start_rel": start_rel,
            "url": url,
            "read_only": True,
            "pages": result.pages,
            "files": result.files,
            "bytes": result.bytes,
            "errors": result.errors,
            "saved_at": time.strftime("%Y-%m-%d %H:%M"),
        }
    finally:
        shutil.rmtree(temp_parent, ignore_errors=True)
