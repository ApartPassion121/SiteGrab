"""Checks for saved text snapshots and change reports."""

from __future__ import annotations

import gzip
import json
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from sitegrab import changes as changes_module
from sitegrab import paths as paths_module
from sitegrab import webui as webui_module
from sitegrab import webui_report as webui_report_module

ROOT = Path(__file__).resolve().parent.parent


def _page(title, body):
    return ("<!doctype html><html><head><meta charset=\"utf-8\"><title>%s</title>"
            "</head><body>%s</body></html>" % (title, body))


class _Origin:
    """A small mutable website with no ETag or Last-Modified headers."""

    def __init__(self):
        self.pages = {}
        self.lock = threading.Lock()
        origin = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                path = urlsplit(self.path).path
                with origin.lock:
                    body = origin.pages.get(path)
                if body is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = body.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.url = "http://127.0.0.1:%d/" % self.server.server_address[1]

    def set(self, pages):
        with self.lock:
            self.pages = dict(pages)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _http(port, path, payload=None, token=None, method=None):
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (port, path), data=data,
        method=method or ("POST" if data is not None else "GET"))
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-SiteGrab", token)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def _json_response(port, path, payload=None, token=None):
    status, body, _headers = _http(port, path, payload, token)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        data = {}
    return status, data


def _marker(site):
    return json.loads((Path(site) / ".sitegrab").read_text(encoding="utf-8"))


def _snapshot_files(site):
    folder = Path(site) / changes_module.SNAPSHOT_DIR
    if not folder.is_dir():
        return []
    return sorted(folder.glob("*.json.gz"))


def _run_update(app, site_name, timeout=30):
    started = app.update_site({"name": site_name})
    if not started.get("started"):
        app.start_queue()
    thread = app.thread
    if thread is not None:
        thread.join(timeout=timeout)
    return app.status().get("result") or {}


def _check_storage_and_helpers(tmp, check):
    failures = []
    site = tmp / "change-unit-site"
    site.mkdir(parents=True, exist_ok=True)
    marker = {
        "url": "https://unit.example/", "start": "index.html", "paths": {},
        "snapshots": {"enabled": False}, "update": {"depth": 2},
    }
    (site / ".sitegrab").write_text(json.dumps(marker), encoding="utf-8")
    kept = paths_module.marker_settings(marker)
    if not check("site markers keep the snapshot choice",
                 kept.get("snapshots") == {"enabled": False}
                 and (kept.get("update") or {}).get("depth") == 2,
                 repr(kept)[:200]):
        failures.append("snapshot marker setting")
    changes_module.set_enabled(str(site), True)
    marker_after = _marker(site)
    if not check("snapshots can be enabled per saved site",
                 changes_module.snapshots_enabled(str(site))
                 and (marker_after.get("snapshots") or {}).get("enabled") is True):
        failures.append("snapshot enable")
    markup = (
        "<html><head><title>Hidden test</title><style>.x{color:red}</style></head><body>"
        "<p>Intro.</p>"
        "<span hidden>secret span</span><p>After hidden span.</p>"
        "<img src='x.png' alt='' aria-hidden='true'>"
        "<input type='hidden' name='token' value='secret value'><br hidden>"
        "<p>After hidden void.</p>"
        "<span aria-hidden='true'>secret aria</span><p>After hidden icon.</p>"
        "<div style='display: none'><b>style secret</b></div><p>After style hidden.</p>"
        "<div><span hidden>implicit secret</div><p>After implicit close.</p>"
        "<div hidden><span>nested secret</span></div><p>After nested hidden.</p>"
        "<p style='visibility: hidden'>visibility secret</p><p>After visibility hidden.</p>"
        "<svg><title>icon title</title><text>svg secret</text></svg><p>After hidden svg.</p>"
        "<script>var secret_code = 1;</script><p>Final visible.</p>"
        "</body></html>"
    )
    title, extracted = changes_module.extract_text(markup)
    visible_phrases = ("Intro.", "After hidden span.", "After hidden void.",
                       "After hidden icon.", "After style hidden.",
                       "After implicit close.", "After nested hidden.",
                       "After visibility hidden.", "After hidden svg.", "Final visible.")
    hidden_phrases = ("secret span", "secret aria", "style secret", "implicit secret",
                      "nested secret", "visibility secret", "icon title",
                      "svg secret", "secret_code")
    if not check("text extraction keeps text after hidden and void markup",
                 title == "Hidden test"
                 and all(phrase in extracted for phrase in visible_phrases)
                 and not any(phrase in extracted for phrase in hidden_phrases),
                 "title=%r text=%r" % (title, extracted[:400])):
        failures.append("hidden markup extraction")
    hidden_site = tmp / "change-hidden-site"
    hidden_site.mkdir(parents=True, exist_ok=True)
    (hidden_site / ".sitegrab").write_text(json.dumps({
        "url": "https://hidden.example/", "start": "index.html", "paths": {}}),
        encoding="utf-8")

    def write_hidden(icon, price):
        (hidden_site / "index.html").write_text(
            _page("Hidden site", "<p>Intro.</p>"
                  "<span aria-hidden='true'>%s</span>"
                  "<img src='x.png' alt='' hidden><p>Price is %s dollars.</p>"
                  % (icon, price)), encoding="utf-8")

    write_hidden("icon one", "ten")
    changes_module.capture_site(str(hidden_site))
    time.sleep(0.01)
    write_hidden("icon two", "twenty")
    price_report = changes_module.capture_site(str(hidden_site)).get("report") or {}
    price_ids = [item["id"] for item in changes_module.list_snapshots(str(hidden_site))]
    price_detail = changes_module.compare_site(str(hidden_site), price_ids[0], price_ids[1])
    price_blocks = ((price_detail.get("changed") or [{}])[0]).get("blocks") or []
    time.sleep(0.01)
    write_hidden("icon three", "twenty")
    hidden_only = changes_module.capture_site(str(hidden_site)).get("report") or {}
    if not check("text changes below hidden markup appear in saved reports",
                 (price_report.get("summary") or {}).get("changed") == 1
                 and any("ten" in block.get("old", "")
                         and "twenty" in block.get("new", "")
                         for block in price_blocks)
                 and hidden_only.get("summary") == {"added": 0, "removed": 0,
                                                     "changed": 0, "unchanged": 1},
                 repr((price_report.get("summary"), price_blocks,
                       hidden_only.get("summary")))[:400]):
        failures.append("hidden markup report")
    repeated = "This sentence repeats in the visible page body. " * 400
    (site / "index.html").write_text(
        _page("Unit home",
              "<style>.SECRET_STYLE{color:red}</style>"
              "<h1>Unit home</h1><p>%s</p>"
              "<script>var SECRET_SCRIPT = 'hidden';</script>" % repeated),
        encoding="utf-8")
    (site / "old.html").write_text(_page("Old page", "<p>Old page text.</p>"),
                                   encoding="utf-8")
    manifest = {"version": 1, "entries": {
        "https://unit.example/index.html": {
            "local_path": "index.html", "status": "complete", "kind": "page"},
        "https://unit.example/old.html": {
            "local_path": "old.html", "status": "failed", "kind": "page"},
    }}
    (site / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    first = changes_module.capture_site(str(site), url="https://unit.example/")
    files = _snapshot_files(site)
    gzip_ok = False
    visible_only = False
    compressed_small = False
    failed_excluded = False
    if first.get("saved") and len(files) == 1 and files[0].is_file():
        try:
            with open(files[0], "rb") as handle:
                compressed = handle.read()
            gzip_ok = compressed[:2] == b"\x1f\x8b"
            raw = gzip.decompress(compressed).decode("utf-8")
            payload = json.loads(raw)
            page = (payload.get("pages") or {}).get("index.html") or {}
            text = page.get("text") or ""
            visible_only = ("This sentence repeats" in text
                            and "SECRET_SCRIPT" not in raw
                            and "SECRET_STYLE" not in raw
                            and "<h1>" not in raw)
            compressed_small = len(compressed) < len(raw) // 4
            failed_excluded = "old.html" not in (payload.get("pages") or {})
        except Exception:
            gzip_ok = visible_only = compressed_small = failed_excluded = False
    if not check("text snapshots are compressed and hold visible text only",
                 first.get("saved") is True and first.get("snapshot", {}).get("page_count") == 1
                 and gzip_ok and visible_only and compressed_small and failed_excluded,
                 "saved=%r gzip=%r visible=%r small=%r failed=%r"
                 % (first.get("saved"), gzip_ok, visible_only,
                    compressed_small, failed_excluded)):
        failures.append("snapshot storage")
    time.sleep(0.01)
    (site / "index.html").write_text(
        _page("Unit home renamed", "<h1>Unit home</h1><p>Short new text.</p>"),
        encoding="utf-8")
    second = changes_module.capture_site(str(site), url="https://unit.example/")
    report = second.get("report") or {}
    changed = (report.get("changed") or [{}])[0]
    if not check("a title-only and text change keeps a report summary",
                 (report.get("summary") or {}).get("changed") == 1
                 and changed.get("title_changed") is True
                 and changed.get("text_changed") is True
                 and not changed.get("blocks")):
        failures.append("snapshot report summary")
    metas = changes_module.list_snapshots(str(site))
    detailed = changes_module.compare_site(str(site), metas[0]["id"], metas[1]["id"])
    changed = (detailed.get("changed") or [{}])[0]
    if not check("detailed reports include old and new title and text blocks",
                 changed.get("old_title") == "Unit home"
                 and changed.get("new_title") == "Unit home renamed"
                 and any("repeats" in block.get("old", "")
                         and "Short new text." in block.get("new", "")
                         for block in changed.get("blocks") or []),
                 repr(changed)[:300]):
        failures.append("snapshot detailed diff")
    dirty = tmp / "change-escape-site"
    dirty.mkdir(parents=True, exist_ok=True)
    (dirty / "index.html").write_text(_page("<b>Old</b>", "<p>Safe old.</p>"),
                                      encoding="utf-8")
    (dirty / ".sitegrab").write_text(json.dumps({
        "url": "https://dirty.example/", "start": "index.html", "paths": {}}),
        encoding="utf-8")
    changes_module.capture_site(str(dirty))
    time.sleep(0.01)
    (dirty / "index.html").write_text(
        _page("<b>New</b>", "<p>&lt;script&gt;alert(1)&lt;/script&gt; Safe new.</p>"),
        encoding="utf-8")
    changes_module.capture_site(str(dirty))
    dirty_metas = changes_module.list_snapshots(str(dirty))
    dirty_report = changes_module.compare_site(
        str(dirty), dirty_metas[0]["id"], dirty_metas[1]["id"])
    dirty_report["changed"][0]["blocks"] = [{
        "old": "<script>alert('old')</script>",
        "new": "<img src=x onerror=alert(1)>",
    }]
    dirty_report["added"] = [{"path": "<x>.html", "title": "<b>added</b>",
                              "excerpt": "<script>bad()</script>"}]
    html = webui_report_module.page("<i>site</i>", dirty_report)
    if not check("report pages escape saved page text and site names",
                 "<script>alert('old')</script>" not in html
                 and "<img src=x onerror=alert(1)>" not in html
                 and "<script>bad()</script>" not in html
                 and "<i>site</i>" not in html
                 and "&lt;script&gt;alert('old')&lt;/script&gt;" in html
                 and "&lt;img src=x onerror=alert(1)&gt;" in html
                 and "&lt;i&gt;site&lt;/i&gt;" in html):
        failures.append("report escaping")
    return failures


def run(tmp, check):
    failures = _check_storage_and_helpers(tmp, check)
    root = tmp / "change-report-root"
    root.mkdir(parents=True, exist_ok=True)
    with _Origin() as origin:
        origin.set({
            "/": _page(
                "Alpha home",
                "<h1>Alpha home</h1><p>Welcome to the Alpha site. "
                "The old sentence lives here.</p>"
                "<a href=\"about/\">About</a> <a href=\"gone/\">Gone</a>"),
            "/about/": _page(
                "About Alpha",
                "<h1>About Alpha</h1><p>This is the old about page.</p>"
                "<a href=\"/\">Home</a>"),
            "/gone/": _page(
                "Gone page",
                "<h1>Gone page</h1><p>Gone page stays the same.</p>"
                "<a href=\"/\">Home</a>"),
        })
        site_name = paths_module.site_key(origin.url)
        site_dir = root / site_name
        app = webui_module.App(
            str(root), "", settings_path=str(tmp / "change-preferences.json"))
        payload = {
            "url": origin.url, "depth": 1, "pages": 20, "threads": 2, "wait": 0,
            "sitemap": False, "ignore_robots": False, "render_js": False,
            "external": False, "overwrite": False,
        }
        app.start_job(payload)
        app.thread.join(timeout=30)
        first_result = app.status().get("result") or {}
        state = changes_module.site_state(str(site_dir))
        recent = next((item for item in app.recent().get("sites") or []
                       if item.get("name") == site_name), {})
        if not check("a saved site starts with one limited text snapshot",
                     first_result.get("pages") == 3
                     and state.get("enabled") is True
                     and state.get("count") == 1
                     and state.get("limit") == changes_module.KEEP_SNAPSHOTS
                     and len(state.get("items") or []) == 1
                     and state.get("report") is None
                     and (recent.get("snapshots") or {}).get("count") == 1
                     and (first_result.get("change_report") or {}).get("available") is False,
                     repr((state, recent.get("snapshots"),
                           first_result.get("change_report")))[:300]):
            failures.append("snapshot first save")
        app.save_site_update({"name": site_name, "update": {
            "depth": 1, "pages": 20, "render_js": False, "render_scroll": False,
            "selected_pages": []}})
        origin.set({
            "/": _page(
                "Alpha home",
                "<h1>Alpha home</h1><p>Welcome to the Beta site. "
                "The new sentence lives here.</p><a href=\"new/\">New</a>"),
            "/gone/": _page(
                "Gone page",
                "<h1>Gone page</h1><p>Gone page stays the same.</p>"
                "<a href=\"/\">Home</a>"),
            "/new/": _page(
                "New page",
                "<h1>New page</h1><p>Fresh page with new content.</p>"
                "<a href=\"/\">Home</a>"),
        })
        second_result = _run_update(app, site_name)
        state = changes_module.site_state(str(site_dir))
        items = state.get("items") or []
        brief = second_result.get("change_report") or {}
        summary = (state.get("report") or {}).get("summary") or {}
        if not check("Update reports pages added, removed and changed",
                     len(items) == 2
                     and summary == {"added": 1, "removed": 1, "changed": 1,
                                     "unchanged": 1}
                     and brief.get("available") is True
                     and brief.get("summary") == summary
                     and (site_dir / "about" / "index.html").is_file(),
                     repr((second_result.get("change_report"),
                           (state.get("report") or {}).get("summary"), len(items)))[:320]):
            failures.append("snapshot update report")
        first_id = items[0]["id"] if len(items) == 2 else ""
        second_id = items[1]["id"] if len(items) == 2 else ""
        alpha_id = first_id
        detailed = app.snapshot_report({
            "name": site_name, "from": first_id, "to": second_id}).get("report") or {}
        added_paths = [item.get("path") for item in detailed.get("added") or []]
        removed_paths = [item.get("path") for item in detailed.get("removed") or []]
        changed = detailed.get("changed") or []
        home_diff = next((item for item in changed
                          if item.get("path") == "index.html"), {})
        block_ok = any("Alpha site" in block.get("old", "")
                       and "old sentence" in block.get("old", "")
                       and "Beta site" in block.get("new", "")
                       and "new sentence" in block.get("new", "")
                       for block in home_diff.get("blocks") or [])
        if not check("changed text shows old and new words for each page",
                     added_paths == ["new/index.html"]
                     and removed_paths == ["about/index.html"]
                     and [item.get("path") for item in changed] == ["index.html"]
                     and block_ok,
                     repr(detailed)[:400]):
            failures.append("snapshot detailed report")
        report_page = webui_report_module.page(site_name, detailed)
        if not check("report page has added, removed and side-by-side changed text",
                     all(part in report_page for part in (
                         "Change report", "Pages added", "Pages removed",
                         "Changed pages", "Old text", "New text",
                         "Fresh page with new content.",
                         "This is the old about page.",
                         "Alpha site", "Beta site", "new/index.html",
                         "about/index.html")),
                     report_page[:240]):
            failures.append("report page")
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), webui_module.make_handler(app))
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        try:
            report_path = ("/report?site=%s&from=%s&to=%s&theme=light"
                           % (site_name, first_id, second_id))
            status, body, headers = _http(
                port, report_path + "&key=" + app.token)
            report_text = body.decode("utf-8", "replace")
            unauth_status, _unauth_body, _ = _http(port, report_path)
            same_status, same_data = _json_response(
                port, "/api/recent/snapshots/compare",
                {"name": site_name, "from": first_id, "to": first_id}, app.token)
            reverse_status, reverse_data = _json_response(
                port, "/api/recent/snapshots/compare",
                {"name": site_name, "from": second_id, "to": first_id}, app.token)
            missing_status, _missing, _ = _http(
                port, "/report?site=%s&from=nope&to=%s&key=%s"
                % (site_name, second_id, app.token))
            missing_text = _missing.decode("utf-8", "replace")
            api_status, api_data = _json_response(
                port, "/api/recent/snapshots/compare",
                {"name": site_name, "from": first_id, "to": second_id},
                app.token)
            if not check("report opens as a page and the compare API checks dates",
                         status == 200
                         and "text/html" in (headers.get("Content-Type") or "")
                         and "Change report" in report_text
                         and "Old text" in report_text and "New text" in report_text
                         and "Alpha site" in report_text and "Beta site" in report_text
                         and 'data-theme="light"' in report_text
                         and unauth_status == 403
                         and same_status == 400
                         and reverse_status == 400
                         and missing_status == 400
                         and "This report cannot be shown" in missing_text
                         and api_status == 200
                         and (api_data.get("report") or {}).get("summary") == summary
                         and "Save an earlier" not in (reverse_data.get("error") or ""),
                         repr((status, unauth_status, same_status, reverse_status,
                               missing_status, api_status,
                               same_data.get("error"), reverse_data.get("error")))[:400]):
                failures.append("report endpoint")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

        origin.set({
            "/": _page(
                "Alpha home",
                "<h1>Alpha home</h1><p>Welcome to the Gamma site. "
                "The third sentence lives here.</p><a href=\"new/\">New</a>"),
            "/gone/": _page(
                "Gone page",
                "<h1>Gone page</h1><p>Gone page stays the same.</p>"
                "<a href=\"/\">Home</a>"),
            "/new/": _page(
                "New page",
                "<h1>New page</h1><p>Fresh page with new content.</p>"
                "<a href=\"/\">Home</a>"),
        })
        third_result = _run_update(app, site_name)
        items = changes_module.list_snapshots(str(site_dir))
        first_id = items[0]["id"] if len(items) == 3 else ""
        third_id = items[-1]["id"] if len(items) == 3 else ""
        far_report = app.snapshot_report({
            "name": site_name, "from": first_id, "to": third_id}).get("report") or {}
        far_text = webui_report_module.page(site_name, far_report)
        if not check("any two saved dates can be compared",
                     (far_report.get("summary") or {}) == {
                         "added": 1, "removed": 1, "changed": 1, "unchanged": 1}
                     and "Alpha site" in far_text and "Gamma site" in far_text
                     and "Beta site" not in far_text
                     and (third_result.get("change_report") or {}).get("available") is True,
                     repr((len(items), far_report.get("summary")))[:280]):
            failures.append("snapshot compare any dates")

        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), webui_module.make_handler(app))
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        try:
            bad_toggle, _ = _json_response(
                port, "/api/recent/snapshots/toggle",
                {"name": site_name, "enabled": "maybe"}, app.token)
            bad_name, _ = _json_response(
                port, "/api/recent/snapshots/delete",
                {"name": "../outside"}, app.token)
            off_status, off_data = _json_response(
                port, "/api/recent/snapshots/toggle",
                {"name": site_name, "enabled": False}, app.token)
            marker_off = _marker(site_dir)
            origin.set({
                "/": _page(
                    "Alpha home",
                    "<h1>Alpha home</h1><p>Welcome to the Delta site. "
                    "A fourth sentence lives here.</p><a href=\"new/\">New</a>"),
                "/gone/": _page(
                    "Gone page",
                    "<h1>Gone page</h1><p>Gone page stays the same.</p>"
                    "<a href=\"/\">Home</a>"),
                "/new/": _page(
                    "New page",
                    "<h1>New page</h1><p>Fresh page with new content.</p>"
                    "<a href=\"/\">Home</a>"),
            })
            off_update = _run_update(app, site_name)
            count_off = len(changes_module.list_snapshots(str(site_dir)))
            marker_after_update = _marker(site_dir)
            if not check("snapshots can be turned off and updates keep the choice",
                         bad_toggle == 400 and bad_name == 400
                         and off_status == 200
                         and (off_data.get("snapshots") or {}).get("enabled") is False
                         and (off_data.get("snapshots") or {}).get("count") == 3
                         and (marker_off.get("snapshots") or {}).get("enabled") is False
                         and (off_update.get("change_report") or {}).get("available") is False
                         and count_off == 3
                         and (marker_after_update.get("snapshots") or {}).get("enabled") is False,
                         repr((off_status, count_off,
                               off_update.get("change_report"),
                               marker_after_update.get("snapshots")))[:320]):
                failures.append("snapshot off setting")
            on_status, on_data = _json_response(
                port, "/api/recent/snapshots/toggle",
                {"name": site_name, "enabled": True}, app.token)
            baseline_count = (on_data.get("snapshots") or {}).get("count")
            origin.set({
                "/": _page(
                    "Alpha home",
                    "<h1>Alpha home</h1><p>Welcome to the Epsilon site. "
                    "A fifth sentence lives here.</p><a href=\"new/\">New</a>"),
                "/gone/": _page(
                    "Gone page",
                    "<h1>Gone page</h1><p>Gone page stays the same.</p>"
                    "<a href=\"/\">Home</a>"),
                "/new/": _page(
                    "New page",
                    "<h1>New page</h1><p>Fresh page with new content.</p>"
                    "<a href=\"/\">Home</a>"),
            })
            on_update = _run_update(app, site_name)
            if not check("turning snapshots on saves a baseline for the next update",
                         on_status == 200 and on_data.get("captured") is True
                         and baseline_count == 4
                         and (on_update.get("change_report") or {}).get("available") is True
                         and ((on_update.get("change_report") or {}).get("summary")
                              or {}).get("changed") == 1,
                         repr((on_status, baseline_count,
                               on_update.get("change_report")))[:300]):
                failures.append("snapshot on baseline")
            for index, word in enumerate(("Zeta", "Eta")):
                origin.set({
                    "/": _page(
                        "Alpha home",
                        "<h1>Alpha home</h1><p>Welcome to the %s site. "
                        "Another sentence lives here.</p><a href=\"new/\">New</a>" % word),
                    "/gone/": _page(
                        "Gone page",
                        "<h1>Gone page</h1><p>Gone page stays the same.</p>"
                        "<a href=\"/\">Home</a>"),
                    "/new/": _page(
                        "New page",
                        "<h1>New page</h1><p>Fresh page with new content.</p>"
                        "<a href=\"/\">Home</a>"),
                })
                _run_update(app, site_name)
            capped = changes_module.list_snapshots(str(site_dir))
            total_meta = sum(int(item.get("size") or 0) for item in capped)
            if not check("snapshots stay within the count and space limits",
                         len(capped) == changes_module.KEEP_SNAPSHOTS
                         and total_meta <= changes_module.MAX_TOTAL_BYTES
                         and changes_module.site_state(str(site_dir)).get("count")
                         == changes_module.KEEP_SNAPSHOTS
                         and alpha_id not in [item["id"] for item in capped],
                         "count=%d size=%d" % (len(capped), total_meta)):
                failures.append("snapshot limits")
            old_report_id = capped[0]["id"] if capped else ""
            old_report_to = capped[-1]["id"] if capped else ""
            delete_status, delete_data = _json_response(
                port, "/api/recent/snapshots/delete", {"name": site_name}, app.token)
            after_delete = changes_module.site_state(str(site_dir))
            old_report_status, old_report_body, _ = _http(
                port, "/report?site=%s&from=%s&to=%s&key=%s"
                % (site_name, old_report_id, old_report_to, app.token))
            old_report_text = old_report_body.decode("utf-8", "replace")
            if not check("saved snapshots can be deleted and reports then explain why",
                         delete_status == 200
                         and delete_data.get("deleted") == changes_module.KEEP_SNAPSHOTS
                         and int(delete_data.get("freed") or 0) > 0
                         and after_delete.get("count") == 0
                         and after_delete.get("items") == []
                         and after_delete.get("report") is None
                         and after_delete.get("enabled") is True
                         and not (site_dir / changes_module.SNAPSHOT_DIR).exists()
                         and old_report_status == 400
                         and "This report cannot be shown" in old_report_text,
                         repr((delete_status, delete_data.get("deleted"),
                               after_delete.get("count"), old_report_status))[:300]):
                failures.append("snapshot delete")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        app.close_viewers()
    return failures
