"""Checks for saved-site Settings and their linked server profiles."""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from sitegrab import servers as servers_module
from sitegrab import site_profiles as site_profiles_module
from sitegrab import webui as webui_module
from tests.support import (Results, attempt, profile_fields, server_item,
                           site_item)


def _saved_file(result):
    return (result.get("saved") or {}).get("file") or ""


def _marker(site):
    return json.loads((Path(site) / ".sitegrab").read_text(encoding="utf-8"))


class _Fixture:
    """One saved-site root, its apps and its server profiles."""

    def __init__(self, tmp, name):
        self.base = Path(tmp)
        self.root = self.base / name
        self.root.mkdir(parents=True, exist_ok=True)
        self.profile_dir = self.base / (name + "-profiles")
        self.apps = []
        self.app = self.reopen()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        for app in self.apps:
            app.close_viewers()

    def reopen(self, root=None):
        app = webui_module.App(str(root or self.root))
        app.servers = servers_module.ServerManager(str(self.profile_dir))
        self.apps.append(app)
        return app

    def add_site(self, name, url=None, pages=(("index.html", "Home"),),
                 extra=None):
        site = self.root / name
        site.mkdir(parents=True, exist_ok=True)
        for filename, text in pages:
            path = site / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("<h1>%s</h1>\n" % text, encoding="utf-8")
        if url is not None:
            marker = {"url": url, "start": pages[0][0], "paths": {}}
            if extra:
                marker.update(extra)
            (site / ".sitegrab").write_text(json.dumps(marker),
                                            encoding="utf-8")
        return site

    def save(self, site_name, folder, name, **overrides):
        payload = profile_fields(folder, name, **overrides)
        if site_name is not None:
            payload["site"] = site_name
        return self.app.save_server(payload)

    def site(self, name):
        return site_item(self.app, name)

    def profile(self, file_name):
        return server_item(self.app, file_name)

    def recent(self):
        return {item.get("name"): item
                for item in self.app.recent().get("sites") or []}

    def marker(self, site):
        return _marker(site)

    def running(self, file_name):
        return self.app.servers.running.get(file_name) or {}

    def stop(self, file_name):
        self.app.servers.stop(file_name)

    def viewers(self):
        return list(self.app.viewers.keys())


@contextmanager
def _opened_urls(app, module=servers_module):
    urls = []
    real_open_url = module.open_url
    module.open_url = lambda url: urls.append(url) or True
    try:
        yield urls
    finally:
        module.open_url = real_open_url
        app.close_viewers()


@contextmanager
def _viewer_flags(app):
    flags = []
    real_open_viewer = app._open_viewer
    app._open_viewer = (
        lambda site_dir, start_file="", relay=False:
        flags.append(relay) or {"ok": True})
    try:
        yield flags
    finally:
        app._open_viewer = real_open_viewer


@contextmanager
def _live_json_server(seen):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            seen.append((self.path, self.headers.get("Cookie")))
            body = b'{"preserved": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield "http://127.0.0.1:%d/" % server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def _http_status(port, path):
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d%s" % (port, path), timeout=10) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def _check_profile_link(tmp, results):
    with _Fixture(tmp, "site-settings") as fx:
        shop = fx.add_site("shop", "https://shop.example/", (
            ("index.html", "Saved home"),
            ("custom.html", "Configured start")))
        initial = fx.site("shop")
        results.match(
            "recent site has no server before Settings",
            (bool(initial), bool(initial.get("server_file"))),
            (True, False), "site settings initial")

        saved = fx.save("shop", shop, "Shop server",
                        template="spa", spa="yes", start="custom.html")
        server_file = _saved_file(saved)
        profile = fx.profile(server_file)
        linked = fx.site("shop")
        results.match(
            "Settings links a profile to its saved site",
            (bool(server_file), fx.marker(shop).get("server"),
             linked.get("server_file"), linked.get("server_name"),
             profile.get("folder"), profile.get("start"),
             profile.get("template")),
            (True, server_file, server_file, "Shop server",
             str(shop), "custom.html", "spa"),
            "site settings link")

        with _opened_urls(fx.app) as opened_urls:
            opened = fx.app.open_target({
                "target": "site-path", "path": str(shop),
                "start": str(shop / "index.html"), "relay": False,
            })
            running = fx.profile(server_file)
            fx.save("shop", shop, "Shop edited", template="files",
                    start="index.html", spa="no", file=server_file)
            reopened = fx.app.open_target({
                "target": "site-path", "path": str(shop),
                "start": str(shop / "index.html"), "relay": False,
            })
            edited = fx.profile(server_file)
        first_url = opened_urls[0] if opened_urls else ""
        last_url = opened_urls[-1] if opened_urls else ""
        results.match(
            "Open uses the server profile linked to the saved site",
            (opened.get("server"), running.get("running"),
             running.get("status"), len(opened_urls) >= 2,
             first_url == opened.get("url"),
             first_url.startswith("http://127.0.0.1:"),
             first_url.endswith("/custom.html")),
            (server_file, True, "Running on this Mac", True, True, True, True),
            "site settings open")
        results.match(
            "Open restarts a running profile after Settings changes",
            (reopened.get("server"), last_url.endswith("/index.html"),
             edited.get("running"), edited.get("url") == last_url),
            (server_file, True, True, True), "site settings running edit")

        second = fx.save("shop", shop, "Shop second")
        second_file = _saved_file(second)
        switched = fx.site("shop")
        results.match(
            "Saving Settings again selects the new configuration",
            (bool(second_file), second_file != server_file,
             switched.get("server_file"), switched.get("server_name")),
            (True, True, second_file, "Shop second"), "site settings switch")

        picked = fx.app.select_site_server({"site": "shop",
                                            "file": server_file})
        results.match(
            "Settings can pick one of several profiles for a site",
            (picked.get("site", {}).get("linked"),
             picked.get("site", {}).get("server_file"),
             fx.site("shop").get("server_file")),
            (True, server_file, server_file), "site settings pick")


def _check_live_site(tmp, results):
    with _Fixture(tmp, "site-settings-live") as fx:
        site = fx.add_site("shop-live", "https://live.example/app/",
                           (("index.html", "Live home"),))
        saved = fx.save("shop-live", site, "Live shop", template="live-only",
                        mode="open", start="",
                        target="https://live.example/app/")
        file_name = _saved_file(saved)
        with _opened_urls(fx.app) as opened_urls:
            opened = fx.app.open_target({
                "target": "site-path", "path": str(site), "start": "",
                "relay": False,
            })
        results.match(
            "Live site only Settings links and Open uses the live address",
            (bool(file_name), saved.get("site", {}).get("linked"),
             fx.site("shop-live").get("server_file"),
             opened.get("server"), opened_urls),
            (True, True, file_name, file_name,
             ["https://live.example/app/"]),
            "site settings live only")


def _check_connection(tmp, results):
    with _Fixture(tmp, "connection") as fx:
        shop = fx.add_site("conn-shop", "https://conn.example/")
        fx.add_site("conn-other", "https://other.example/")
        saved = fx.save("conn-shop", shop, "Conn shop")
        file_name = _saved_file(saved)
        default = fx.site("conn-shop")
        fx.app.set_site_connection({"name": "conn-shop",
                                    "connection": "relay"})
        recent = fx.recent()
        relay_profile = fx.profile(file_name)
        with _opened_urls(fx.app) as _urls:
            opened = fx.app.open_target({
                "target": "site-path", "path": str(shop), "start": "",
                "relay": False,
            })
            relay_running = fx.running(file_name).get("relay")
            fx.app.set_site_connection({"name": "conn-shop",
                                        "connection": "saved"})
            saved_profile = fx.profile(file_name)
            opened_saved = fx.app.open_target({
                "target": "site-path", "path": str(shop), "start": "",
                "relay": True,
            })
            saved_running = fx.running(file_name).get("relay")
        results.match(
            "Saved site connection controls relay for a configured profile",
            (bool(file_name), default.get("connection"),
             (recent.get("conn-shop") or {}).get("connection"),
             (recent.get("conn-shop") or {}).get("relay"),
             (recent.get("conn-other") or {}).get("connection"),
             (relay_profile.get("mode"), relay_profile.get("template")),
             (saved_profile.get("mode"), saved_profile.get("template")),
             opened.get("server"), relay_running,
             opened_saved.get("server"), saved_running),
            (True, "saved", "relay", True, "saved", ("files", "files"),
             ("files", "files"), file_name, True, file_name, False),
            "site connection profile relay")


def _check_preserve_relay(tmp, results):
    cookie_path = tmp / "preserve-relay-cookies.json"
    cookie_data = json.dumps({"cookies": [{
        "name": "sid", "value": "relay", "domain": "127.0.0.1",
        "path": "/",
    }]})
    cookie_path.write_text(cookie_data, encoding="utf-8")
    seen = []
    with _Fixture(tmp, "connection-preserve") as fx:
        site = fx.add_site("relay-shop", "https://origin.example/",
                           (("index.html", "Preserve relay"),))
        with _live_json_server(seen) as origin:
            with _opened_urls(fx.app) as _urls:
                saved = fx.save("relay-shop", site, "Relay shop",
                                template="relay-auth", mode="relay",
                                cookies=str(cookie_path), target=origin)
                file_name = _saved_file(saved)
                off = fx.app.set_site_connection({
                    "name": "relay-shop", "connection": "saved"})
                marker_off = fx.marker(site)
                profile_off = fx.profile(file_name)
                start_off = fx.app.start_server({"file": file_name})
                off_shown = fx.running(file_name)
                off_status, _ = _http_status(off_shown.get("port", 0),
                                             "/live.json")
                fx.stop(file_name)
                cookie_path.unlink()
                profile_missing = fx.profile(file_name)
                start_missing = fx.app.start_server({"file": file_name})
                missing_running = bool(
                    start_missing.get("server", {}).get("running"))
                fx.stop(file_name)
                cookie_path.write_text(cookie_data, encoding="utf-8")
                on = fx.app.set_site_connection({
                    "name": "relay-shop", "connection": "relay"})
                marker_on = fx.marker(site)
                profile_on = fx.profile(file_name)
                opened_on = fx.app.open_target({
                    "target": "site-path", "path": str(site), "start": "",
                    "relay": False,
                })
                on_shown = fx.running(file_name)
                on_status, on_body = _http_status(on_shown.get("port", 0),
                                                  "/first.json")
                seen_on = list(seen)
                off_running = fx.app.set_site_connection({
                    "name": "relay-shop", "connection": "saved"})
                off_running_shown = fx.running(file_name)
                off_running_status, _ = _http_status(
                    off_running_shown.get("port", 0), "/second.json")
                seen_after_off = list(seen)
                on_running = fx.app.set_site_connection({
                    "name": "relay-shop", "connection": "relay"})
                on_running_shown = fx.running(file_name)
                on_running_status, on_running_body = _http_status(
                    on_running_shown.get("port", 0), "/third.json")
                seen_final = list(seen)
                profile_final = fx.profile(file_name)
                marker_final = fx.marker(site)
    expected_fields = ("relay", "relay-auth", origin, str(cookie_path))
    preserved = b'"preserved": true'

    def fields(profile):
        return (profile.get("mode"), profile.get("template"),
                profile.get("target"), profile.get("cookies"))

    observed = {
        "file": bool(file_name),
        "kept": all(fields(profile) == expected_fields
                    for profile in (profile_off, profile_missing,
                                    profile_on, profile_final)),
        "missing_error": profile_missing.get("error") == "",
        "off": (off.get("site", {}).get("connection"),
                marker_off.get("connection"),
                start_off.get("server", {}).get("running"),
                off_shown.get("relay"), off_status, missing_running),
        "on": (on.get("site", {}).get("connection"),
               marker_on.get("connection"), opened_on.get("server"),
               on_shown.get("relay"), on_status, preserved in on_body,
               seen_on[-1:]),
        "off_running": (off_running.get("restarted"),
                        off_running_shown.get("relay"),
                        off_running_status, seen_after_off),
        "on_running": (on_running.get("restarted"),
                       on_running_shown.get("relay"), on_running_status,
                       preserved in on_running_body, seen_final[-1:]),
        "marker_final": marker_final.get("connection"),
    }
    results.match(
        "Relay settings stay saved when the site relay is switched off and on",
        observed,
        {
            "file": True, "kept": True, "missing_error": True,
            "off": ("saved", "saved", True, False, 404, True),
            "on": ("relay", "relay", file_name, True, 200, True,
                   [("/first.json", "sid=relay")]),
            "off_running": (True, False, 404, seen_on),
            "on_running": (True, True, 200, True,
                           [("/third.json", "sid=relay")]),
            "marker_final": "relay",
        },
        "site relay preserved settings")


def _check_viewer_switch(tmp, results):
    with _Fixture(tmp, "connection-viewer-switch") as fx:
        site = fx.add_site("viewer-shop", "https://viewer-switch.example/",
                           (("index.html", "Viewer switch"),))
        with _opened_urls(fx.app, module=webui_module) as _urls:
            fx.app.set_site_connection({"name": "viewer-shop",
                                        "connection": "relay"})
            opened = fx.app.open_target({
                "target": "site-path", "path": str(site), "start": "",
            })
            keys_before = fx.viewers()
            off = fx.app.set_site_connection({"name": "viewer-shop",
                                              "connection": "saved"})
            keys_after = fx.viewers()
        results.match(
            "Built-in viewer stops when the relay choice changes",
            (opened.get("ok"), len(keys_before),
             keys_before[0][1] if keys_before else None,
             off.get("stopped_viewer"), keys_after,
             fx.site("viewer-shop").get("connection")),
            (True, 1, True, True, [], "saved"),
            "built-in viewer relay switch")


def _check_no_address(tmp, results):
    with _Fixture(tmp, "connection-no-url") as fx:
        site = fx.add_site("conn-no-url", None,
                           (("index.html", "No address"),))
        error = attempt(lambda: fx.app.set_site_connection({
            "name": "conn-no-url", "connection": "relay"}))
        results.match(
            "relay on needs a saved site address",
            ("no live address" in error,
             fx.site("conn-no-url").get("connection"),
             (site / ".sitegrab").exists()),
            (True, "saved", False), "site connection address needed")


def _check_standalone(tmp, results):
    with _Fixture(tmp, "site-settings-standalone") as fx:
        shop = fx.add_site("shop", "https://shop.example/", (
            ("index.html", "Saved home"),
            ("custom.html", "Configured start")))
        saved = fx.save("shop", shop, "Shop server",
                        template="spa", spa="yes", start="custom.html")
        server_file = _saved_file(saved)
        fx.save("shop", shop, "Shop second")
        fx.app.select_site_server({"site": "shop", "file": server_file})
        standalone = fx.base / "standalone-game"
        standalone.mkdir()
        (standalone / "index.html").write_text("<h1>Standalone</h1>\n",
                                              encoding="utf-8")
        standalone_file = _saved_file(
            fx.save(None, standalone, "Standalone game"))
        listing = fx.app.servers_status().get("servers") or []
        recent_names = [item.get("name") for item in
                        fx.app.recent().get("sites") or []]
        linked = fx.app.servers.profile_for_folder(
            str(shop), site_profiles_module.site_server_file(str(shop)))
        results.match(
            "Standalone profiles stay accessible and separate from saved sites",
            (any(item.get("file") == standalone_file
                 and item.get("folder") == str(standalone)
                 for item in listing),
             fx.profile(standalone_file).get("status"),
             "standalone-game" in recent_names, "shop" in recent_names,
             linked.get("file")),
            (True, "Stopped", False, True, server_file),
            "standalone profile")
        marker_before = fx.marker(shop).get("server")
        mismatch = fx.save("shop", standalone, "Elsewhere")
        results.match(
            "Settings save with another folder does not claim a link",
            (mismatch.get("site", {}).get("linked"),
             fx.marker(shop).get("server")),
            (False, marker_before), "site settings folder mismatch")


def _check_restart(tmp, results):
    with _Fixture(tmp, "settings-restart") as fx:
        site = fx.add_site("shop", "https://shop.example/", (
            ("index.html", "Saved home"),
            ("custom.html", "Configured start")))
        server_file = _saved_file(fx.save("shop", site, "Shop edited"))
        fx.app.set_site_connection({"name": "shop", "connection": "relay"})
        restart_app = fx.reopen()
        restart_site = site_item(restart_app, "shop")
        with _opened_urls(restart_app) as _urls:
            opened = restart_app.open_target({
                "target": "site-path", "path": str(site),
                "start": str(site / "index.html"),
            })
            running = (restart_app.servers.running.get(server_file)
                       or {}).get("relay")
        results.match(
            "Settings survive an app restart",
            (restart_site.get("connection"), restart_site.get("server_file"),
             restart_site.get("server_name"), opened.get("server"), running),
            ("relay", server_file, "Shop edited", server_file, True),
            "settings restart")


def _check_update(tmp, results, url, crawl):
    with _Fixture(tmp, "settings-update") as fx:
        updated, _ = crawl(url + "about/", fx.root, 0, sitemap=False)
        site = Path(updated.site_dir)
        start = Path(updated.start_file).relative_to(site).as_posix()
        server_file = _saved_file(
            fx.save(site.name, site, "Update shop", start=start))
        fx.app.set_site_connection({"name": site.name, "connection": "relay"})
        crawl(url + "about/", fx.root, 0, overwrite=True, sitemap=False)
        marker = fx.marker(site)
        recent = fx.site(site.name)
        results.match(
            "Site update keeps server and connection settings",
            (bool(server_file), marker.get("server"),
             marker.get("connection"), recent.get("server_file"),
             recent.get("connection")),
            (True, server_file, "relay", server_file, "relay"),
            "settings update marker")


def _check_moves(tmp, results):
    with _Fixture(tmp, "settings-move") as fx:
        site = fx.add_site("moved-source", "https://move.example/",
                           (("index.html", "Move me"),))
        server_file = _saved_file(fx.save("moved-source", site,
                                          "Moved server"))
        fx.app.set_site_connection({"name": "moved-source",
                                    "connection": "relay"})
        moved = fx.root / "moved-target"
        os.rename(str(site), str(moved))
        recent = fx.site("moved-target")
        profile = fx.profile(server_file)
        with _opened_urls(fx.app) as _urls:
            opened = fx.app.open_target({
                "target": "site-path", "path": str(moved), "start": "",
            })
            running = fx.running(server_file).get("relay")
        results.match(
            "Settings stay linked after the saved site folder moves",
            (bool(server_file), profile.get("folder"),
             recent.get("server_file"), recent.get("connection"),
             opened.get("server"), running),
            (True, str(moved), server_file, "relay", server_file, True),
            "settings moved site")
        moved_root = tmp / "settings-move-root-renamed"
        os.rename(str(fx.root), str(moved_root))
        new_app = fx.reopen(moved_root)
        new_site = site_item(new_app, "moved-target")
        new_profile = server_item(new_app, server_file)
        results.match(
            "Settings stay linked after the download folder moves",
            (new_profile.get("folder"), new_site.get("server_file"),
             new_site.get("connection")),
            (str(moved_root / "moved-target"), server_file, "relay"),
            "settings moved root")


def _check_legacy(tmp, results):
    with _Fixture(tmp, "settings-legacy") as fx:
        legacy = fx.add_site(
            "legacy-site", "https://legacy.example/",
            (("index.html", "Legacy"),),
            extra={"date": "2020-01-01 00:00"})
        plain = fx.add_site("plain-site", None, (("index.html", "Plain"),))
        sites = fx.recent()
        with _viewer_flags(fx.app) as flags:
            for site in (legacy, plain):
                fx.app.open_target({"target": "site-path", "path": str(site),
                                    "start": ""})
        legacy_item = sites.get("legacy-site") or {}
        plain_item = sites.get("plain-site") or {}
        results.match(
            "Older saved sites open with saved files by default",
            (legacy_item.get("connection"),
             bool(legacy_item.get("server_file")),
             plain_item.get("connection"),
             bool(plain_item.get("server_file")), flags),
            ("saved", False, "saved", False, [False, False]),
            "settings older sites")


def run(tmp, check, url, crawl):
    results = Results(check)
    for scenario in (_check_profile_link, _check_live_site, _check_connection,
                     _check_preserve_relay, _check_viewer_switch,
                     _check_no_address, _check_standalone):
        scenario(tmp, results)
    print("\nSettings survive updates")
    _check_restart(tmp, results)
    _check_update(tmp, results, url, crawl)
    _check_moves(tmp, results)
    _check_legacy(tmp, results)
    return results.failures
