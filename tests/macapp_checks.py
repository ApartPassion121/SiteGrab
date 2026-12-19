"""Checks for the Mac app bundle and its contents."""

from __future__ import annotations

import json
import os
import plistlib
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from sitegrab import webui as webui_module
from tests.release_checks import load_release_module

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_SELF_TEST_CHECKS = (
    "window_visible", "window_title", "window_subtitle_running",
    "toolbar_start_button", "toolbar_stop_button",
    "start_disabled_when_running", "stop_enabled_when_running",
    "initial_page_loaded", "initial_page_url", "menu_quit_item",
    "menu_search_item", "menu_search_shortcut",
    "webview_navigation", "search_menu_navigation", "search_menu_focus",
    "search_menu_results", "search_menu_highlights",
    "change_report_button", "report_sheet_opened",
    "report_sheet_content", "report_sheet_done_button", "report_sheet_closed",
    "toolbar_stop_click", "stopped_phase",
    "stopped_subtitle", "stopped_page", "start_enabled_when_stopped",
    "stop_disabled_when_stopped", "stopped_port_closed",
    "toolbar_start_click", "restart_running", "restart_subtitle",
    "restart_page_loaded", "start_disabled_when_running_again",
    "stop_enabled_when_running_again",
)


class AppPaths:
    """The paths inside the built Mac app bundle."""

    def __init__(self, root):
        self.root = Path(root)
        self.bundle = self.root / "SiteGrab.app"
        self.executable = self.bundle / "Contents" / "MacOS" / "SiteGrab"
        self.icon = self.bundle / "Contents" / "Resources" / "AppIcon.icns"
        self.info = self.bundle / "Contents" / "Info.plist"
        packaged = self.bundle / "Contents" / "Resources" / "app"
        self.launcher = packaged / "bin" / "sitegrab"
        self.package = packaged / "sitegrab"


def _read_interface(process, timeout=12.0):
    lines = queue.Queue()

    def read_lines():
        try:
            while True:
                line = process.stdout.readline()
                if not line:
                    break
                lines.put(line)
        finally:
            lines.put(None)

    threading.Thread(target=read_lines, daemon=True).start()
    deadline = time.time() + timeout
    while True:
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        try:
            line = lines.get(timeout=remaining)
        except queue.Empty:
            break
        if line is None:
            break
        match = re.search(r"SITEGRAB_URL=(http://127\.0\.0\.1:(\d+)/)",
                          line.decode("utf-8", "replace"))
        if match:
            return match.group(1), int(match.group(2))
    return "", 0


def _port_closed(port):
    if not port:
        return False
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return False
    except OSError:
        return True


def _url_port_closed(url):
    try:
        port = urllib.parse.urlparse(str(url)).port or 0
    except ValueError:
        return False
    return port > 0 and _port_closed(port)


def _start_backend(paths, env, parent_pid=None):
    if parent_pid is not None:
        env = dict(env, SITEGRAB_PARENT_PID=str(parent_pid))
    return subprocess.Popen(
        [sys.executable, str(paths.launcher), "--gui",
         "--no-browser", "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


def _backend_env(tmp):
    return dict(os.environ, HOME=str(tmp / "app-home"),
                PYTHONUNBUFFERED="1",
                SITEGRAB_PARENT_PID=str(os.getpid()))


def _stop_process(process, timeout=5):
    if process is not None and process.poll() is None:
        process.kill()
        try:
            process.wait(timeout=timeout)
        except Exception:
            pass


def _bundle_metadata_checks(paths, check):
    info = {}
    if paths.info.exists():
        try:
            with open(paths.info, "rb") as handle:
                info = plistlib.load(handle)
        except Exception:
            info = {}
    ok = (
        info.get("CFBundleExecutable") == "SiteGrab"
        and info.get("CFBundleIdentifier") == "local.sitegrab.app"
        and info.get("CFBundleIconFile") == "AppIcon"
        and info.get("CFBundleShortVersionString") == webui_module.__version__
        and info.get("LSMinimumSystemVersion") == "11.0"
        and "NSDownloadsFolderUsageDescription" in info
        and (info.get("NSAppTransportSecurity") or {}).get(
            "NSAllowsLocalNetworking") is True
        and paths.executable.exists()
        and os.access(str(paths.executable), os.X_OK)
        and paths.icon.exists() and paths.icon.stat().st_size > 1000
        and paths.launcher.exists()
        and os.access(str(paths.launcher), os.X_OK)
    )
    if check("Mac app bundle has its program, icon and Info.plist",
             ok, "%r" % (info.get("CFBundleIdentifier"),)):
        return []
    return ["Mac app bundle"]


def _bundle_copy_checks(paths, check):
    release = load_release_module(paths.root)
    expected_files = release.tree_files(paths.root / "sitegrab") or {}
    actual_files = release.tree_files(paths.package) or {}
    same_files = not release.compare_trees(paths.root / "sitegrab", paths.package)
    launcher_same = not release.compare_file(
        paths.root / "bin" / "sitegrab", paths.launcher, "bin/sitegrab")
    if not check("Mac app carries the current SiteGrab files and templates",
                 same_files and launcher_same,
                 "%d packaged, %d source" % (len(actual_files), len(expected_files))):
        return ["Mac app files"]
    return []


def _bundle_platform_checks(paths, check):
    archs = []
    signed = False
    if paths.executable.exists():
        try:
            archs = subprocess.run(["lipo", "-archs", str(paths.executable)],
                                   capture_output=True, text=True,
                                   timeout=30).stdout.split()
        except Exception:
            archs = []
        try:
            verify = subprocess.run(
                ["codesign", "--verify", "--deep", "--strict", str(paths.bundle)],
                capture_output=True, text=True, timeout=30)
            signed = verify.returncode == 0
        except Exception:
            signed = False
    if check("Mac app is signed for Apple and Intel Macs",
             "arm64" in archs and "x86_64" in archs and signed,
             "archs=%s signed=%s" % (" ".join(archs), signed)):
        return []
    return ["Mac app architectures"]


def _bundle_doc_checks(root, check):
    readme_text = (root / "README.md").read_text(encoding="utf-8")
    source_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((root / "macapp").glob("*.swift"))
        if path.name != "make_icon.swift"
    )
    ok = ("**SiteGrab.app**" in readme_text
          and "**Start**" in readme_text
          and "**Stop**" in readme_text
          and "Command-Q" in readme_text
          and "WKWebView" in source_text
          and 'makeToolbarButton(title: "Start"' in source_text
          and 'makeToolbarButton(title: "Stop"' in source_text
          and 'withTitle: "Quit \\(appDisplayName)"' in source_text
          and "Search Saved Pages…" in source_text
          and "Command-Shift-F" in readme_text
          and "searchSavedPages" in source_text
          and "ReportSheetController" in source_text
          and 'command == "open-report"' in source_text
          and "beginSheet(window)" in source_text
          and (root / "macapp" / "build.sh").exists())
    if check("Mac app start, buttons and quit are in the docs and source", ok):
        return []
    return ["Mac app docs and controls"]


def _backend_port_checks(tmp, check, paths):
    failures = []
    app_proc = None
    stop_code = None
    port = 0
    backend_url = ""
    page_ok = False
    try:
        app_proc = _start_backend(paths, _backend_env(tmp))
        backend_url, port = _read_interface(app_proc)
        if backend_url:
            try:
                with urllib.request.urlopen(backend_url, timeout=8) as response:
                    page_ok = (response.status == 200
                               and b"SiteGrab" in response.read())
            except Exception:
                page_ok = False
        if not check("app backend on port 0 prints its real local address",
                     backend_url.startswith("http://127.0.0.1:%d/" % port)
                     and port > 0 and page_ok,
                     "%s page=%s" % (backend_url, page_ok)):
            failures.append("app backend port 0")
        if app_proc.poll() is None:
            app_proc.terminate()
            try:
                stop_code = app_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                app_proc.kill()
                app_proc.wait(timeout=5)
        if not check("app backend stops cleanly on SIGTERM",
                     port > 0 and stop_code == 0 and _port_closed(port),
                     "code=%s closed=%s" % (stop_code, _port_closed(port))):
            failures.append("app backend SIGTERM")
    finally:
        _stop_process(app_proc)
    return failures


def _backend_parent_watch_checks(tmp, check, paths):
    watch_proc = None
    parent_proc = None
    watch_code = None
    watch_port = 0
    watch_url = ""
    try:
        parent_proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(2.0)"])
        watch_proc = _start_backend(paths, _backend_env(tmp),
                                    parent_pid=parent_proc.pid)
        watch_url, watch_port = _read_interface(watch_proc)
        parent_proc.wait(timeout=10)
        try:
            watch_code = watch_proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            watch_proc.kill()
            watch_proc.wait(timeout=5)
        if check("app backend stops when its app is gone",
                 bool(watch_url) and watch_code == 0
                 and _port_closed(watch_port),
                 "url=%s code=%s closed=%s"
                 % (watch_url, watch_code, _port_closed(watch_port))):
            return []
        return ["app backend parent watch"]
    finally:
        _stop_process(watch_proc)
        _stop_process(parent_proc)


def _self_test_checks_ok(checks):
    return (isinstance(checks, dict)
            and all(checks.get(name) is True
                    for name in REQUIRED_SELF_TEST_CHECKS)
            and all(value is True for value in checks.values()))


def _seed_report_site(home):
    """Make one saved site with two snapshots for the app sheet test."""
    from sitegrab import changes
    site = home / "Downloads" / "SiteGrab" / "sheet-site"
    site.mkdir(parents=True, exist_ok=True)
    marker = {"url": "https://sheet.example/", "start": "index.html", "paths": {}}
    (site / ".sitegrab").write_text(json.dumps(marker), encoding="utf-8")
    old = ("<!doctype html><html><head><title>Sheet page</title></head>"
           "<body><h1>Sheet page</h1><p>Old words on the saved page.</p></body></html>")
    new = ("<!doctype html><html><head><title>Sheet page</title></head>"
           "<body><h1>Sheet page</h1><p>New words on the saved page.</p></body></html>")
    (site / "index.html").write_text(old, encoding="utf-8")
    changes.capture_site(str(site), url="https://sheet.example/")
    time.sleep(0.02)
    (site / "index.html").write_text(new, encoding="utf-8")
    changes.capture_site(str(site), url="https://sheet.example/")


def _run_app_self_test(tmp, paths):
    result_path = tmp / "app-self-test.json"
    home = tmp / "app-home"
    home.mkdir(exist_ok=True)
    _seed_report_site(home)
    env = dict(os.environ, HOME=str(tmp / "app-home"),
               SITEGRAB_PYTHON=sys.executable,
               SITEGRAB_APP_TEST_RESULT=str(result_path),
               PYTHONDONTWRITEBYTECODE="1")
    app_test = None
    app_code = None
    app_error = ""
    try:
        if paths.executable.exists():
            app_test = subprocess.Popen(
                [str(paths.executable)], stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, env=env, text=True)
            try:
                app_out, app_err = app_test.communicate(timeout=75)
                app_code = app_test.returncode
                app_error = (app_err or app_out or "")[-400:]
            except subprocess.TimeoutExpired:
                app_test.kill()
                app_out, app_err = app_test.communicate(timeout=5)
                app_code = -1
                app_error = "timeout: " + (app_err or app_out or "")[-300:]
    except Exception as exc:
        app_error = str(exc)
    finally:
        _stop_process(app_test)
    self_test = {}
    if result_path.is_file():
        try:
            self_test = json.loads(result_path.read_text(encoding="utf-8"))
        except Exception as exc:
            app_error = (app_error + " result: " + str(exc)).strip()
    return app_code, app_error, self_test


def _gui_self_test_checks(tmp, check, paths):
    app_code, app_error, self_test = _run_app_self_test(tmp, paths)
    checks_ok = _self_test_checks_ok(self_test.get("checks"))
    closed_after = (_url_port_closed(self_test.get("first_url", ""))
                    and _url_port_closed(self_test.get("second_url", "")))
    if check("Mac app window, toolbar and WebView work",
             app_code == 0 and self_test.get("ok") is True and checks_ok
             and closed_after,
             "code=%s closed=%s result=%s"
             % (app_code, closed_after,
                repr(self_test if self_test else app_error)[:320])):
        return []
    return ["Mac app window toolbar WebView"]


def run(tmp, check):
    failures = []
    paths = AppPaths(ROOT)
    failures.extend(_bundle_metadata_checks(paths, check))
    failures.extend(_bundle_copy_checks(paths, check))
    failures.extend(_bundle_platform_checks(paths, check))
    failures.extend(_bundle_doc_checks(ROOT, check))
    failures.extend(_backend_port_checks(tmp, check, paths))
    failures.extend(_backend_parent_watch_checks(tmp, check, paths))
    failures.extend(_gui_self_test_checks(tmp, check, paths))
    return failures
