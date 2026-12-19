"""Checks for the local web interface and its page assets."""

from __future__ import annotations

import json
import socket
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from sitegrab import openers as openers_module
from sitegrab import webui as webui_module
from sitegrab import webui_assets as webui_assets_module

ROOT = Path(__file__).resolve().parent.parent


def check_assets(check):
    """Check that the page is split into separate files and joined again."""
    failures = []
    ui_dir = ROOT / "sitegrab" / "ui"
    source = (ROOT / "sitegrab" / "webui.py").read_text(encoding="utf-8")
    script_names = (
        "app_core.js", "app_recent.js", "app_search.js", "app_changes.js",
        "app_picker.js", "app_servers.js", "app_ai.js", "app_events.js",
    )
    names = ("page.html", "style.css") + script_names
    if not check("interface files are split into HTML, CSS and script groups",
                 all((ui_dir / name).is_file() for name in names)
                 and not (ui_dir / "app.js").exists()
                 and tuple(webui_assets_module.SCRIPT_FILES) == script_names
                 and (ROOT / "sitegrab" / "webui_assets.py").is_file()
                 and "from .webui_assets import PAGE" in source
                 and '<style>\n:root{' not in source
                 and "<script>\nconst TOKEN" not in source):
        failures.append("webui asset split")
    page = webui_module.PAGE
    if not check("page assets join without placeholders",
                 "{{style}}" not in page and "{{script}}" not in page
                 and webui_assets_module.STYLE in page
                 and webui_assets_module.SCRIPT in page
                 and all((ui_dir / name).read_text(encoding="utf-8").rstrip("\n")
                         in webui_assets_module.SCRIPT for name in script_names)
                 and page.startswith("<!doctype html>")
                 and page.rstrip().endswith("</html>")
                 and webui_assets_module.PAGE == page):
        failures.append("webui asset join")
    changes_ui = webui_assets_module.SCRIPT
    page_ok = (
        'id="site-changes"' in page
        and 'id="open-change-report"' in page
        and "appendSiteChangeCard(row, site)" in changes_ui
        and "renderSettingsChangeCard(fresh)" in changes_ui
        and "function buildChangeCard(site)" in changes_ui
        and "function openChangeReport(site, from, to)" in changes_ui
        and 'bridge.postMessage({command: "open-report", url: url})' in changes_ui
        and 'window.open(url, "_blank")' in changes_ui
        and "/api/recent/snapshots/compare" in source
        and "/api/recent/snapshots/toggle" in page
        and "/api/recent/snapshots/delete" in page
        and '"/report?" + params.toString()' in changes_ui
    )
    if not check("one change report card is shared by Saved sites and site settings",
                 page_ok):
        failures.append("change report card assets")
    search_ok = (
        'id="library-search"' in page
        and 'id="library-rebuild-index"' in page
        and 'id="library-search-panel"' in page
        and 'id="library-search-status"' in page
        and 'id="library-search-error"' in page
        and 'id="library-results"' in page
        and 'placeholder="Search saved pages"' in page
        and 'id="library-search-note"' in page
        and "Searches every saved page in every saved site" in page
        and '"/api/recent/search"' in changes_ui
        and '"/api/recent/rebuild-index"' in changes_ui
        and '"/api/recent/open"' in changes_ui
        and "appendMarkedParts" in changes_ui
        and 'document.createElement("mark")' in changes_ui
        and "/api/recent/search" in source
        and "/api/recent/rebuild-index" in source
        and "/api/recent/open" in source
        and 'id="library-search"' in page
        and "setLibrarySearchQuery" in changes_ui
    )
    if not check("Saved sites has one library search box, results and Rebuild index",
                 search_ok):
        failures.append("library search assets")
    return failures


def safety_checks(tmp, check):
    failures = []
    length_checks = (
        webui_module._body_length("12") == 12
        and webui_module._body_length(None) == 0
        and webui_module._body_length(" -1 ") is None
        and webui_module._body_length("not a number") is None
    )
    if not check("bad Content-Length values are rejected", length_checks):
        failures.append("webui content length")
    conn_root = tmp / "webui-root"
    conn_site = conn_root / "conn-site"
    conn_site.mkdir(parents=True)
    (conn_site / "index.html").write_text("<h1>Conn</h1>\n", encoding="utf-8")
    (conn_site / ".sitegrab").write_text(json.dumps({
        "url": "https://conn.example/", "start": "index.html", "paths": {},
    }), encoding="utf-8")
    webui_app = webui_module.App(str(conn_root), "")
    webui_page = webui_app.page()
    if not check("download options no longer hide a global relay switch",
                 'id="relay"' not in webui_page
                 and 'relay: $("relay").checked' not in webui_page
                 and 'id="server-connection-row"' in webui_page
                 and 'id="site-connection-saved"' in webui_page
                 and 'id="site-connection-relay"' in webui_page
                 and "Use saved files" in webui_page
                 and "Fill missing files from the live site" in webui_page
                 and "needs internet" in webui_page
                 and "Saved scripts can still make their own network requests" in webui_page
                 and "/api/recent/connection" in webui_page
                 and "saveSiteConnection" in webui_page):
        failures.append("webui relay")
    relay_flags = []
    real_open_viewer = webui_app._open_viewer
    webui_app._open_viewer = (
        lambda site_dir, start_file="", relay=False:
        relay_flags.append(relay) or {"ok": True})
    try:
        webui_app.open_target({"target": "site-path",
                               "path": str(conn_site), "relay": True})
        saved_conn = webui_app.set_site_connection({"name": "conn-site",
                                                    "connection": "relay"})
        webui_app.open_target({"target": "site-path",
                               "path": str(conn_site)})
        saved_saved = webui_app.set_site_connection({"name": "conn-site",
                                                     "relay": False})
        webui_app.open_target({"target": "site-path",
                               "path": str(conn_site)})
    finally:
        webui_app._open_viewer = real_open_viewer
    conn_marker = json.loads((conn_site / ".sitegrab").read_text("utf-8"))
    if not check("saved site connection is remembered per site and used by Open",
                 relay_flags == [False, True, False]
                 and saved_conn.get("site", {}).get("relay") is True
                 and saved_saved.get("site", {}).get("connection") == "saved"
                 and conn_marker.get("connection") == "saved",
                 repr((relay_flags, saved_conn, saved_saved))[:240]):
        failures.append("webui relay pass")
    webui_server = ThreadingHTTPServer(("127.0.0.1", 0),
                                      webui_module.make_handler(webui_app))
    webui_server.daemon_threads = True
    webui_thread = threading.Thread(target=webui_server.serve_forever,
                                    daemon=True)
    webui_thread.start()
    webui_port = webui_server.server_address[1]

    def raw_post(content_length):
        client = socket.create_connection(("127.0.0.1", webui_port), timeout=5)
        try:
            request = (
                "POST /api/start HTTP/1.1\r\n"
                "Host: 127.0.0.1:%d\r\n"
                "X-SiteGrab: %s\r\n"
                "Content-Length: %s\r\n\r\n"
                % (webui_port, webui_app.token, content_length)
            ).encode("ascii")
            client.sendall(request)
            return client.recv(4096)
        finally:
            client.close()

    try:
        malformed = raw_post("not a number")
        negative = raw_post("-1")
        if not check("bad Content-Length headers get 400",
                     b" 400 " in malformed.split(b"\r\n", 1)[0]
                     and b" 400 " in negative.split(b"\r\n", 1)[0],
                     "%r %r" % (malformed[:80], negative[:80])):
            failures.append("webui content length request")
    finally:
        webui_server.shutdown()
        webui_server.server_close()
        webui_thread.join(timeout=5)

    race_root = tmp / "webui-race"
    race_site = race_root / "site"
    race_site.mkdir(parents=True)
    (race_site / "index.html").write_text(
        "<!doctype html><h1>Race</h1>\n", encoding="utf-8")
    race_app = webui_module.App(str(race_root), "")
    start_barrier = threading.Barrier(2)
    started_servers = []
    start_lock = threading.Lock()
    real_start_viewer = webui_module.start_viewer

    def racing_start_viewer(site, **kwargs):
        server, port = real_start_viewer(site, **kwargs)
        with start_lock:
            started_servers.append(server)
        start_barrier.wait(timeout=5)
        return server, port

    old_open_url = webui_module.open_url
    webui_module.start_viewer = racing_start_viewer
    webui_module.open_url = lambda url: True
    race_errors = []

    def open_race_viewer():
        try:
            race_app._open_viewer(str(race_site), "index.html")
        except Exception as exc:
            race_errors.append(str(exc))

    race_threads = [threading.Thread(target=open_race_viewer, daemon=True)
                    for _ in range(2)]
    try:
        for thread in race_threads:
            thread.start()
        for thread in race_threads:
            thread.join(timeout=20)
    finally:
        webui_module.start_viewer = real_start_viewer
        webui_module.open_url = old_open_url
    live_servers = [server for server, _ in race_app.viewers.values()]
    stopped_servers = [server for server in started_servers
                       if server not in live_servers]
    stopped_socket = getattr(stopped_servers[0], "socket", None) if stopped_servers else None
    race_ok = (
        not race_errors
        and len(started_servers) == 2
        and len(race_app.viewers) == 1
        and len(live_servers) == 1
        and len(stopped_servers) == 1
        and (stopped_socket is None or stopped_socket.fileno() == -1)
    )
    if not check("viewer race keeps one live server", race_ok,
                 "started=%d live=%d errors=%r"
                 % (len(started_servers), len(live_servers), race_errors[:2])):
        failures.append("viewer race")
    race_app.close_viewers()

    opened_urls = []
    old_browser_open = openers_module.webbrowser.open
    openers_module.webbrowser.open = (
        lambda url: opened_urls.append(url) or True)
    try:
        url_ok = openers_module.open_url("http://127.0.0.1:1/")
    finally:
        openers_module.webbrowser.open = old_browser_open
    if not check("URL opener uses the browser",
                 url_ok and opened_urls == ["http://127.0.0.1:1/"]):
        failures.append("url opener")
    if not check("folder opener commands are cross-platform",
                 openers_module.folder_command("a", "darwin") == ["open", "a"]
                 and openers_module.folder_command("a", "linux") == ["xdg-open", "a"]
                 and openers_module.folder_command("a", "win32") is None):
        failures.append("folder opener")

    return failures


def run(tmp, check):
    failures = check_assets(check)
    failures.extend(safety_checks(tmp, check))
    return failures
