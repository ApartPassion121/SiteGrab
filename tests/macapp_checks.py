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


def run(tmp, check):
    failures = []
    app_bundle = ROOT / "SiteGrab.app"
    info_path = app_bundle / "Contents" / "Info.plist"
    info = {}
    if info_path.exists():
        try:
            with open(info_path, "rb") as handle:
                info = plistlib.load(handle)
        except Exception:
            info = {}
    exe_path = app_bundle / "Contents" / "MacOS" / "SiteGrab"
    icon_path = app_bundle / "Contents" / "Resources" / "AppIcon.icns"
    packaged_root = app_bundle / "Contents" / "Resources" / "app" / "sitegrab"
    packaged_launcher = (app_bundle / "Contents" / "Resources" / "app"
                         / "bin" / "sitegrab")
    bundle_ok = (
        info.get("CFBundleExecutable") == "SiteGrab"
        and info.get("CFBundleIdentifier") == "local.sitegrab.app"
        and info.get("CFBundleIconFile") == "AppIcon"
        and info.get("CFBundleShortVersionString") == webui_module.__version__
        and info.get("LSMinimumSystemVersion") == "11.0"
        and "NSDownloadsFolderUsageDescription" in info
        and (info.get("NSAppTransportSecurity") or {}).get(
            "NSAllowsLocalNetworking") is True
        and exe_path.exists() and os.access(str(exe_path), os.X_OK)
        and icon_path.exists() and icon_path.stat().st_size > 1000
        and packaged_launcher.exists()
        and os.access(str(packaged_launcher), os.X_OK)
    )
    if not check("Mac app bundle has its program, icon and Info.plist",
                 bundle_ok, "%r" % (info.get("CFBundleIdentifier"),)):
        failures.append("Mac app bundle")
    release = load_release_module(ROOT)
    expected_files = release.tree_files(ROOT / "sitegrab") or {}
    actual_files = release.tree_files(packaged_root) or {}
    same_files = not release.compare_trees(ROOT / "sitegrab", packaged_root)
    launcher_same = not release.compare_file(
        ROOT / "bin" / "sitegrab", packaged_launcher, "bin/sitegrab")
    if not check("Mac app carries the current SiteGrab files and templates",
                 same_files and launcher_same,
                 "%d packaged, %d source" % (len(actual_files), len(expected_files))):
        failures.append("Mac app files")
    archs = []
    signed = False
    if exe_path.exists():
        try:
            archs = subprocess.run(["lipo", "-archs", str(exe_path)],
                                   capture_output=True, text=True,
                                   timeout=30).stdout.split()
        except Exception:
            archs = []
        try:
            verify = subprocess.run(
                ["codesign", "--verify", "--deep", "--strict", str(app_bundle)],
                capture_output=True, text=True, timeout=30)
            signed = verify.returncode == 0
        except Exception:
            signed = False
    if not check("Mac app is signed for Apple and Intel Macs",
                 "arm64" in archs and "x86_64" in archs and signed,
                 "archs=%s signed=%s" % (" ".join(archs), signed)):
        failures.append("Mac app architectures")
    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    source_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "macapp").glob("*.swift"))
        if path.name != "make_icon.swift"
    )
    if not check("Mac app start, buttons and quit are in the docs and source",
                 "**SiteGrab.app**" in readme_text
                 and "**Start**" in readme_text
                 and "**Stop**" in readme_text
                 and "Command-Q" in readme_text
                 and "WKWebView" in source_text
                 and 'makeToolbarButton(title: "Start"' in source_text
                 and 'makeToolbarButton(title: "Stop"' in source_text
                 and 'withTitle: "Quit \\(appDisplayName)"' in source_text
                 and (ROOT / "macapp" / "build.sh").exists()):
        failures.append("Mac app docs and controls")

    def read_interface(process, timeout=12.0):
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

    backend_env = dict(os.environ, HOME=str(tmp / "app-home"),
                       PYTHONUNBUFFERED="1",
                       SITEGRAB_PARENT_PID=str(os.getpid()))

    def start_backend(parent_pid=None):
        env = dict(backend_env)
        if parent_pid is not None:
            env["SITEGRAB_PARENT_PID"] = str(parent_pid)
        return subprocess.Popen(
            [sys.executable, str(packaged_launcher), "--gui",
             "--no-browser", "--port", "0"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)

    def port_closed(port):
        if not port:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return False
        except OSError:
            return True

    app_proc = None
    stop_code = None
    port = 0
    page_ok = False
    try:
        app_proc = start_backend()
        backend_url, port = read_interface(app_proc)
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
                     port > 0 and stop_code == 0 and port_closed(port),
                     "code=%s closed=%s" % (stop_code, port_closed(port))):
            failures.append("app backend SIGTERM")
    finally:
        if app_proc is not None and app_proc.poll() is None:
            app_proc.kill()
            try:
                app_proc.wait(timeout=5)
            except Exception:
                pass

    watch_proc = None
    parent_proc = None
    watch_code = None
    watch_port = 0
    watch_url = ""
    try:
        parent_proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(2.0)"])
        watch_proc = start_backend(parent_proc.pid)
        watch_url, watch_port = read_interface(watch_proc)
        parent_proc.wait(timeout=10)
        try:
            watch_code = watch_proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            watch_proc.kill()
            watch_proc.wait(timeout=5)
        if not check("app backend stops when its app is gone",
                     bool(watch_url) and watch_code == 0
                     and port_closed(watch_port),
                     "url=%s code=%s closed=%s"
                     % (watch_url, watch_code, port_closed(watch_port))):
            failures.append("app backend parent watch")
    finally:
        for proc in (watch_proc, parent_proc):
            if proc is not None and proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass

    result_path = tmp / "app-self-test.json"
    (tmp / "app-home").mkdir(exist_ok=True)
    app_test_env = dict(os.environ, HOME=str(tmp / "app-home"),
                        SITEGRAB_PYTHON=sys.executable,
                        SITEGRAB_APP_TEST_RESULT=str(result_path),
                        PYTHONDONTWRITEBYTECODE="1")
    app_test = None
    app_code = None
    app_error = ""
    try:
        if exe_path.exists():
            app_test = subprocess.Popen(
                [str(exe_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=app_test_env, text=True)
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
        if app_test is not None and app_test.poll() is None:
            app_test.kill()
            try:
                app_test.wait(timeout=5)
            except Exception:
                pass
    self_test = {}
    if result_path.is_file():
        try:
            self_test = json.loads(result_path.read_text(encoding="utf-8"))
        except Exception as exc:
            app_error = (app_error + " result: " + str(exc)).strip()
    checks = self_test.get("checks")
    required_checks = (
        "window_visible", "window_title", "window_subtitle_running",
        "toolbar_start_button", "toolbar_stop_button",
        "start_disabled_when_running", "stop_enabled_when_running",
        "initial_page_loaded", "initial_page_url", "menu_quit_item",
        "webview_navigation", "toolbar_stop_click", "stopped_phase",
        "stopped_subtitle", "stopped_page", "start_enabled_when_stopped",
        "stop_disabled_when_stopped", "stopped_port_closed",
        "toolbar_start_click", "restart_running", "restart_subtitle",
        "restart_page_loaded", "start_disabled_when_running_again",
        "stop_enabled_when_running_again",
    )
    checks_ok = (isinstance(checks, dict)
                 and all(checks.get(name) is True
                         for name in required_checks)
                 and all(value is True for value in checks.values()))

    def url_port_closed(url):
        try:
            port = urllib.parse.urlparse(str(url)).port or 0
        except ValueError:
            return False
        return port > 0 and port_closed(port)

    closed_after = (url_port_closed(self_test.get("first_url", ""))
                    and url_port_closed(self_test.get("second_url", "")))
    if not check("Mac app window, toolbar and WebView work",
                 app_code == 0 and self_test.get("ok") is True and checks_ok
                 and closed_after,
                 "code=%s closed=%s result=%s"
                 % (app_code, closed_after,
                    repr(self_test if self_test else app_error)[:320])):
        failures.append("Mac app window toolbar WebView")

    return failures
