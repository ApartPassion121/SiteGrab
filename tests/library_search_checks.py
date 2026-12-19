"""Checks for library-wide search across saved sites."""

from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from sitegrab import paths as paths_module
from sitegrab import search as search_module
from sitegrab import servers as servers_module
from sitegrab import webui as webui_module
from tests.support import profile_fields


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


def _http(port, path, payload=None, token=None):
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (port, path), data=data,
        method="POST" if data is not None else "GET")
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("X-SiteGrab", token)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _json_response(port, path, payload=None, token=None):
    status, body = _http(port, path, payload, token)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        data = {}
    return status, data


def _run_update(app, site_name, timeout=30):
    started = app.update_site({"name": site_name})
    if not started.get("started"):
        app.start_queue()
    thread = app.thread
    if thread is not None:
        thread.join(timeout=timeout)
    return app.status().get("result") or {}


@contextmanager
def _opened_urls(module):
    urls = []
    real_open = module.open_url
    module.open_url = lambda url: urls.append(url) or True
    try:
        yield urls
    finally:
        module.open_url = real_open


def _raises_value_error(callback):
    try:
        callback()
    except ValueError as exc:
        return str(exc)
    return ""


def _check_index_unit(tmp, check):
    failures = []
    filler = " ".join("filler%d" % (index % 20) for index in range(3000))
    long_html = _page(
        "  Unit   Title ",
        "<style>.x{color:red}</style><script>scripttoken</script>"
        "<p>Visible harbor sentence.</p>"
        "<span hidden>hiddenharbor</span>"
        "<p>%s tailmarker</p>" % filler)
    document = search_module.extract_document(long_html)
    if not check("page index keeps visible text within size limits",
                 document["title"] == "Unit Title"
                 and "Visible harbor sentence." in document["text"]
                 and "hiddenharbor" not in document["text"]
                 and "scripttoken" not in document["text"]
                 and "hiddenharbor" not in document["words"]
                 and "scripttoken" not in document["words"]
                 and "tailmarker" in document["words"]
                 and "tailmarker" not in document["text"]
                 and document["truncated"] is True
                 and len(document["text"]) <= search_module.MAX_TEXT_PER_PAGE,
                 repr((document["title"], len(document["text"]),
                       document["truncated"]))[:240]):
        failures.append("library index text limits")
    words, complete = search_module._word_list_info(
        " ".join("unique%04d" % index
                 for index in range(search_module.MAX_WORDS_PER_PAGE + 25)))
    if not check("page index marks an incomplete word list",
                 len(words) == search_module.MAX_WORDS_PER_PAGE
                 and complete is False):
        failures.append("library index word limit")
    pages = {
        "a.html": {"title": "A", "url": "", "words": {"alpha"},
                   "text": "a" * 1000000, "truncated": False,
                   "words_complete": True},
        "b.html": {"title": "B", "url": "", "words": {"beta"},
                   "text": "b" * 1000000, "truncated": False,
                   "words_complete": False},
    }
    data = search_module._build_index(pages)
    total_text = sum(len(text) for text in data["texts"].values())
    if not check("site index limits page text by site",
                 data.get("version") == search_module.INDEX_VERSION
                 and total_text <= search_module.MAX_TEXT_CHARS_PER_SITE
                 and total_text > 1400000
                 and data["pages"][1].get("truncated") is True
                 and data["pages"][1].get("words_complete") is False
                 and data["words"].get("alpha") == [0]
                 and data["words"].get("beta") == [1],
                 repr((total_text, data.get("pages")))[:240]):
        failures.append("library index site text limit")
    site = tmp / "index-response-site"
    site.mkdir(parents=True, exist_ok=True)
    (site / search_module.INDEX_NAME).write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")
    response = json.loads(search_module.index_response(str(site)).decode("utf-8"))
    if not check("viewer index reply leaves out stored page text",
                 "texts" not in response
                 and response.get("version") == search_module.INDEX_VERSION
                 and response.get("pages") == data["pages"]
                 and response.get("words") == data["words"]):
        failures.append("library index viewer reply")
    empty_root = tmp / "empty-library"
    empty_root.mkdir(parents=True, exist_ok=True)
    empty = search_module.library_search(str(empty_root), "harbor")
    if not check("library search works with no saved sites",
                 empty.get("ok") is True and empty.get("results") == []
                 and empty.get("total") == 0 and empty.get("sites") == 0):
        failures.append("library search empty root")
    cap_site = tmp / "index-cap-site"
    cap_site.mkdir(parents=True, exist_ok=True)
    old_cap = search_module.MAX_INDEX_BYTES
    cap_data = {}
    try:
        search_module.MAX_INDEX_BYTES = 700
        cap_pages = {}
        for number in range(12):
            words = {"word%d_%d" % (number, extra) for extra in range(8)}
            words.add("sharedword")
            cap_pages["page%02d.html" % number] = {
                "title": "Page %d" % number,
                "url": "https://cap.example/page%02d.html" % number,
                "words": words, "text": "sentence text here " * 20,
                "truncated": False, "words_complete": True,
            }
        cap_data = search_module._build_index(cap_pages)
        cap_path = cap_site / search_module.INDEX_NAME
        search_module._write_index_file(str(cap_path), cap_data)
        cap_bytes = cap_path.stat().st_size
        cap_parsed = search_module._read_index_file(str(cap_path))
    finally:
        search_module.MAX_INDEX_BYTES = old_cap
    if not check("the index writer keeps files within the site byte cap",
                 cap_bytes <= 700 and cap_parsed is not None
                 and len(search_module._encode_index(cap_data)) <= 700
                 and len(cap_data.get("pages") or []) >= 1
                 and len(cap_data.get("pages") or []) < 12
                 and len(cap_parsed.get("pages") or [])
                 == len(cap_data.get("pages") or [])
                 and cap_parsed.get("words") == cap_data.get("words")
                 and not cap_data.get("texts"),
                 repr((cap_bytes, len(cap_data.get("pages") or []),
                       len(cap_data.get("words") or {})))[:300]):
        failures.append("library index byte cap")
    return failures


def _download(app, url):
    payload = {
        "url": url, "depth": 2, "pages": 20, "threads": 2, "wait": 0,
        "sitemap": False, "ignore_robots": False, "render_js": False,
        "external": False, "overwrite": False,
    }
    app.start_job(payload)
    app.thread.join(timeout=30)
    return app.status().get("result") or {}


def _check_library_flow(tmp, check):
    failures = []
    filler = " ".join("filler%d" % index for index in range(70))
    origin_a = _Origin()
    origin_b = _Origin()
    root = tmp / "library-root"
    root.mkdir(parents=True, exist_ok=True)
    app = webui_module.App(str(root), "",
                           settings_path=str(tmp / "library-preferences.json"))
    try:
        with origin_a, origin_b:
            origin_a.set({
                "/": _page("Alpha Atlas",
                           "<h1>Alpha home</h1><p>Welcome to the lantern harbor. "
                           "The compass rose points north on old maps.</p>"
                           "<a href=\"/guide.html\">Guide</a>"),
                "/guide.html": _page(
                    "Harbor Guide",
                    "<h1>Harbor guide</h1><p>The harbor compass helps sailors "
                    "find the quiet channel at dawn.</p>"
                    "<a href=\"/cjk.html\">CJK</a> "
                    "<a href=\"/tall.html\">Tall</a>"),
                "/cjk.html": _page(
                    "离线指南",
                    "<p>这是搜索功能，离线的 harbor 港口句子。</p>"),
                "/tall.html": _page(
                    "Tall Far Page",
                    "<p>%s A lighthouse beacon shines across the water. %s</p>"
                    % (filler, filler)),
            })
            origin_b.set({
                "/": _page("Beta Blog",
                           "<h1>Beta home</h1><p>Harbor lights and fresh bread "
                           "in the morning.</p><a href=\"/about.html\">About</a>"),
                "/about.html": _page(
                    "About Beta",
                    "<h1>About Beta</h1><p>Old harbor stories and compass "
                    "repairs.</p>"),
            })
            first = _download(app, origin_a.url)
            second = _download(app, origin_b.url)
            site_a_name = paths_module.site_key(origin_a.url)
            site_b_name = paths_module.site_key(origin_b.url)
            site_a_dir = root / site_a_name
            site_b_dir = root / site_b_name
            index_a = {}
            index_b = {}
            try:
                index_a = json.loads((site_a_dir / search_module.INDEX_NAME)
                                     .read_text(encoding="utf-8"))
                index_b = json.loads((site_b_dir / search_module.INDEX_NAME)
                                     .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            if not check("each download writes a per-site index with page text",
                         first.get("pages") == 4 and second.get("pages") == 2
                         and index_a.get("version") == 2
                         and index_b.get("version") == 2
                         and isinstance(index_a.get("texts"), dict)
                         and isinstance(index_b.get("texts"), dict)
                         and len(index_a.get("pages") or []) == 4
                         and len(index_b.get("pages") or []) == 2
                         and "sailors" in " ".join((index_a.get("texts") or {}).values()),
                         repr((first.get("pages"), second.get("pages"),
                               index_a.get("version"), index_b.get("version")))[:240]):
                failures.append("library index after download")
            found = app.search_library({"query": "harbor"})
            expected = {(site_a_name, "index.html"), (site_a_name, "guide.html"),
                        (site_a_name, "cjk.html"), (site_b_name, "index.html"),
                        (site_b_name, "about.html")}
            actual = {(item.get("site"), item.get("page"))
                      for item in found.get("results") or []}
            excerpts_ok = True
            marks_ok = True
            for item in found.get("results") or []:
                excerpt = item.get("excerpt") or ""
                parts = item.get("excerpt_parts") or []
                if not excerpt or not parts:
                    excerpts_ok = False
                    continue
                if "".join(str(part.get("text") or "") for part in parts) != excerpt:
                    excerpts_ok = False
                marked = [str(part.get("text") or "").lower()
                          for part in parts if part.get("mark")]
                if not any(text.startswith("harbor") for text in marked):
                    marks_ok = False
            guide = next((item for item in found.get("results") or []
                          if item.get("site") == site_a_name
                          and item.get("page") == "guide.html"), {})
            if not check("one search finds pages in every saved site with excerpts",
                         found.get("total") == 5 and found.get("sites") == 2
                         and found.get("matched_sites") == 2
                         and found.get("unindexed") == []
                         and actual == expected
                         and excerpts_ok and marks_ok
                         and guide.get("title") == "Harbor Guide"
                         and "sailors" in (guide.get("excerpt") or ""),
                         repr((found.get("total"), found.get("sites"),
                               sorted(actual), guide.get("excerpt")))[:320]):
                failures.append("library search results")
            and_result = app.search_library({"query": "harbor bread"})
            comp_result = app.search_library({"query": "harbor comp"})
            prefix_result = app.search_library({"query": "comp"})
            comp_pages = {(item["site"], item["page"])
                          for item in comp_result.get("results") or []}
            if not check("library search joins words and allows word starts",
                         and_result.get("total") == 1
                         and (and_result["results"][0]["site"],
                              and_result["results"][0]["page"])
                         == (site_b_name, "index.html")
                         and comp_pages == {
                             (site_a_name, "index.html"),
                             (site_a_name, "guide.html"),
                             (site_b_name, "about.html")}
                         and {(item["site"], item["page"])
                              for item in prefix_result.get("results") or []}
                         == comp_pages,
                         repr((and_result.get("total"), sorted(comp_pages)))[:260]):
                failures.append("library search word matching")
            phrase = app.search_library({"query": "compass rose"})
            title_hit = app.search_library({"query": "harbor guide"})
            phrase_first = (phrase.get("results") or [{}])[0]
            title_first = (title_hit.get("results") or [{}])[0]
            stopword = app.search_library({"query": "the harbor"})
            cjk = app.search_library({"query": "搜索"})
            cjk_parts = (cjk.get("results") or [{}])[0].get("excerpt_parts") or []
            cjk_marks = [part.get("text") for part in cjk_parts if part.get("mark")]
            beacon = app.search_library({"query": "beacon"})
            beacon_item = (beacon.get("results") or [{}])[0]
            if not check("library search ranks titles and finds CJK and excerpts",
                         (phrase_first.get("site"), phrase_first.get("page"))
                         == (site_a_name, "index.html")
                         and (title_first.get("site"), title_first.get("page"))
                         == (site_a_name, "guide.html")
                         and stopword.get("total") == 3
                         and all(item.get("page") not in ("cjk.html", "about.html")
                                 for item in stopword.get("results") or [])
                         and cjk.get("total") == 1
                         and (cjk.get("results") or [{}])[0].get("page") == "cjk.html"
                         and "搜索" in cjk_marks
                         and beacon.get("total") == 1
                         and beacon_item.get("page") == "tall.html"
                         and "beacon" in (beacon_item.get("excerpt") or "")
                         and len(beacon_item.get("excerpt") or "")
                         <= search_module.EXCERPT_CHARS + 2,
                         repr((stopword.get("total"), cjk_marks,
                               beacon_item.get("excerpt")))[:300]):
                failures.append("library search ranking and CJK")
            none = app.search_library({"query": "nonexistentword"})
            short_error = _raises_value_error(
                lambda: app.search_library({"query": "a"}))
            long_error = _raises_value_error(
                lambda: app.search_library(
                    {"query": " ".join("word%d" % i for i in range(20))}))
            if not check("library search rejects empty or too large queries",
                         none.get("total") == 0 and none.get("results") == []
                         and "2 letters" in short_error
                         and "12 words" in long_error,
                         repr((none.get("total"), short_error, long_error))[:240]):
                failures.append("library search query limits")

            # The HTTP routes serve search, rebuild and open exact pages.
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0), webui_module.make_handler(app))
            server.daemon_threads = True
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_address[1]
            try:
                denied_status, _ = _json_response(
                    port, "/api/recent/search", {"query": "harbor"})
                api_status, api_data = _json_response(
                    port, "/api/recent/search", {"query": "harbor"},
                    app.token)
                bad_status, bad_data = _json_response(
                    port, "/api/recent/search", {"query": "a"}, app.token)
                with _opened_urls(webui_module) as opened_urls:
                    open_status, open_data = _json_response(
                        port, "/api/recent/open",
                        {"site": site_a_name, "page": "guide.html"}, app.token)
                escaped_status, _ = _json_response(
                    port, "/api/recent/open",
                    {"site": site_a_name, "page": "../outside.html"}, app.token)
                missing_status, _ = _json_response(
                    port, "/api/recent/open",
                    {"site": site_a_name, "page": "not-here.html"}, app.token)
                page_body = ""
                open_url = opened_urls[0] if opened_urls else ""
                if open_url:
                    try:
                        with urllib.request.urlopen(open_url, timeout=10) as reply:
                            page_body = reply.read().decode("utf-8", "replace")
                    except OSError:
                        page_body = ""
                rebuild_status, rebuild_data = _json_response(
                    port, "/api/recent/rebuild-index", {}, app.token)
                if not check("search and rebuild routes work and open the exact page",
                             denied_status == 403
                             and api_status == 200
                             and api_data.get("total") == 5
                             and bad_status == 400 and "error" in bad_data
                             and open_status == 200
                             and open_data.get("url") == open_url
                             and urllib.parse.urlsplit(open_url).path == "/guide.html"
                             and "Harbor guide" in page_body
                             and escaped_status == 400 and missing_status == 400
                             and rebuild_status == 200
                             and rebuild_data.get("ok") is True
                             and rebuild_data.get("sites") == 2
                             and rebuild_data.get("pages") == 6
                             and rebuild_data.get("failed") == [],
                             repr((api_status, open_data, open_status, open_url,
                                   opened_urls, escaped_status, rebuild_data))[:360]):
                    failures.append("library search API")
            finally:
                app.close_viewers()
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

            # A linked server profile also opens the result page, not its start page.
            app.servers = servers_module.ServerManager(str(tmp / "library-profiles"))
            saved = app.save_server(profile_fields(
                str(site_a_dir), "Library A server", start="index.html",
                site=site_a_name))
            saved_file = (saved.get("saved") or {}).get("file") or ""
            profile_body = ""
            with _opened_urls(servers_module):
                profile_result = app.open_library_page(
                    {"site": site_a_name, "page": "cjk.html"})
            profile_url = profile_result.get("url") or ""
            if profile_url:
                try:
                    with urllib.request.urlopen(profile_url, timeout=10) as reply:
                        profile_body = reply.read().decode("utf-8", "replace")
                except OSError:
                    profile_body = ""
            app.servers.stop(saved_file)
            if not check("a linked server opens the exact library result page",
                         bool(saved_file)
                         and urllib.parse.urlsplit(profile_url).path == "/cjk.html"
                         and "离线指南" in profile_body
                         and "Alpha home" not in profile_body,
                         repr((saved_file, profile_url, profile_body[:80]))[:260]):
                failures.append("library open profile page")
            app.delete_server({"file": saved_file})
            command_payload = profile_fields(
                str(site_a_dir), "Library A command", start="",
                site=site_a_name, mode="command", template="game-server",
                command='"%s" -m http.server {port} --bind 127.0.0.1'
                % sys.executable)
            saved_command = app.save_server(command_payload)
            command_file = (saved_command.get("saved") or {}).get("file") or ""
            with _opened_urls(servers_module):
                command_result = app.open_library_page(
                    {"site": site_a_name, "page": "cjk.html"})
            command_url = command_result.get("url") or ""
            command_body = ""
            if command_url:
                try:
                    with urllib.request.urlopen(command_url, timeout=10) as reply:
                        command_body = reply.read().decode("utf-8", "replace")
                except OSError:
                    command_body = ""
            app.servers.stop(command_file)
            if not check("a linked command server opens the exact result page",
                         bool(command_file)
                         and urllib.parse.urlsplit(command_url).path == "/cjk.html"
                         and "离线指南" in command_body,
                         repr((command_file, command_url,
                               command_body[:80]))[:260]):
                failures.append("library open command profile page")
            app.delete_server({"file": command_file})
            open_payload = profile_fields(
                str(site_b_dir), "Library B open", start="",
                site=site_b_name, mode="open", template="live-only",
                target="https://example.com/")
            saved_open_profile = app.save_server(open_payload)
            open_profile_file = (saved_open_profile.get("saved") or {}).get("file") or ""
            with _opened_urls(webui_module) as fallback_urls:
                fallback_result = app.open_library_page(
                    {"site": site_b_name, "page": "about.html"})
            fallback_url = fallback_result.get("url") or ""
            if fallback_url:
                try:
                    with urllib.request.urlopen(fallback_url, timeout=10) as reply:
                        reply.read()
                except OSError:
                    pass
            app.close_viewers()
            if not check("a linked live-link profile falls back to the exact saved page",
                         bool(open_profile_file)
                         and urllib.parse.urlsplit(fallback_url).path == "/about.html"
                         and len(fallback_urls) >= 1,
                         repr((open_profile_file, fallback_result,
                               fallback_urls))[:260]):
                failures.append("library open fallback page")
            app.delete_server({"file": open_profile_file})

            # Update the site; library search must see the new sentence at once.
            origin_a.set({
                "/": origin_a.pages["/"],
                "/guide.html": _page(
                    "Harbor Guide",
                    "<h1>Harbor guide</h1><p>The harbor compass now marks a "
                    "zephyr route to the quiet channel.</p>"
                    "<a href=\"/cjk.html\">CJK</a> "
                    "<a href=\"/tall.html\">Tall</a>"),
                "/cjk.html": origin_a.pages["/cjk.html"],
                "/tall.html": origin_a.pages["/tall.html"],
            })
            app.save_site_update({"name": site_a_name, "update": {
                "depth": 2, "pages": 20, "render_js": False,
                "render_scroll": False, "selected_pages": []}})
            updated = _run_update(app, site_a_name)
            new_word = app.search_library({"query": "zephyr"})
            old_word = app.search_library({"query": "sailors"})
            if not check("library search updates after a download",
                         updated.get("pages") == 4
                         and new_word.get("total") == 1
                         and (new_word["results"][0]["site"],
                              new_word["results"][0]["page"])
                         == (site_a_name, "guide.html")
                         and any(part.get("mark")
                                 and part.get("text") == "zephyr"
                                 for part in new_word["results"][0]
                                 .get("excerpt_parts") or [])
                         and old_word.get("total") == 0,
                         repr((updated.get("pages"), new_word.get("total"),
                               old_word.get("total"),
                               (new_word.get("results") or [{}])[0].get("excerpt"),
                               "zephyr" in (site_a_dir / "guide.html").read_text(
                                   encoding="utf-8"),
                               sorted((json.loads((site_a_dir / search_module.INDEX_NAME)
                                                  .read_text(encoding="utf-8"))
                                       .get("words") or {}).keys() - {
                                           "zephyr", "sailors", "harbor",
                                           "compass", "guide"}),
                               [entry.get("message") for entry in app.log
                                if entry.get("level") in ("warn", "error")]))[:500]):
                failures.append("library search after update")

            # A site with no index is built on first search. Rebuild reads disk again.
            manual = root / "manual-notes"
            manual.mkdir(parents=True, exist_ok=True)
            (manual / ".sitegrab").write_text(json.dumps({
                "url": "https://manual.example/", "start": "index.html",
                "paths": {},
            }), encoding="utf-8")
            (manual / "index.html").write_text(
                _page("Manual Notes",
                      "<p>A zephyr blows over the quiet orchard.</p>"),
                encoding="utf-8")
            (manual / "old.html").write_text(
                _page("Old Manual", "<p>This old page mentions lanterns.</p>"),
                encoding="utf-8")
            lazy = app.search_library({"query": "orchard"})
            lazy_index = {}
            try:
                lazy_index = json.loads((manual / search_module.INDEX_NAME)
                                        .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            (manual / "index.html").write_text(
                _page("Manual Notes",
                      "<p>A comet crosses the quiet meadow.</p>"),
                encoding="utf-8")
            (manual / "extra.html").write_text(
                _page("Extra Manual", "<p>Fresh kumquat sentence.</p>"),
                encoding="utf-8")
            stale = app.search_library({"query": "kumquat"})
            running_error = ""
            with app.lock:
                app.running = True
            try:
                running_error = _raises_value_error(
                    lambda: app.rebuild_library_index({}))
            finally:
                with app.lock:
                    app.running = False
            rebuilt = app.rebuild_library_index({})
            fresh = app.search_library({"query": "kumquat"})
            removed = app.search_library({"query": "orchard"})
            lanterns = app.search_library({"query": "lanterns"})
            if not check("missing indexes build on demand and Rebuild reads disk",
                         lazy.get("total") == 1
                         and lazy["results"][0]["site"] == "manual-notes"
                         and lazy.get("unindexed") == []
                         and lazy_index.get("version") == 2
                         and (lazy_index.get("texts") or {}).get("index.html")
                         and stale.get("total") == 0
                         and "finish" in running_error
                         and rebuilt.get("ok") is True
                         and rebuilt.get("sites") == 3
                         and rebuilt.get("pages") == 9
                         and rebuilt.get("failed") == []
                         and fresh.get("total") == 1
                         and fresh["results"][0]["page"] == "extra.html"
                         and removed.get("total") == 0
                         and lanterns.get("total") == 1
                         and lanterns["results"][0]["page"] == "old.html",
                         repr((lazy.get("total"), stale.get("total"),
                               rebuilt, fresh.get("total"),
                               removed.get("total"), running_error))[:320]):
                failures.append("library rebuild index")
            legacy = {
                "version": 1, "updated": "2025-01-01 00:00",
                "pages": [{"path": "index.html", "title": "Old Manual",
                           "url": ""}],
                "words": {"legacyword": [0]},
            }
            (manual / search_module.INDEX_NAME).write_text(
                json.dumps(legacy), encoding="utf-8")
            upgraded = app.search_library({"query": "legacyword"})
            upgraded_index = {}
            try:
                upgraded_index = json.loads((manual / search_module.INDEX_NAME)
                                            .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            still_fresh = app.search_library({"query": "kumquat"})
            if not check("an old word-only index is rebuilt on the first search",
                         upgraded.get("total") == 0
                         and upgraded_index.get("version") == 2
                         and isinstance(upgraded_index.get("texts"), dict)
                         and len(upgraded_index.get("pages") or []) == 3
                         and still_fresh.get("total") == 1
                         and still_fresh["results"][0]["page"] == "extra.html",
                         repr((upgraded.get("total"), upgraded_index.get("version"),
                               still_fresh.get("total")))[:240]):
                failures.append("library old index upgrade")
    finally:
        app.close_viewers()
    return failures


def _check_failed_pages(tmp, check):
    failures = []
    site = tmp / "failed-page-site"
    site.mkdir(parents=True, exist_ok=True)
    marker = {"url": "https://failed.example/", "start": "index.html",
              "paths": {}}
    (site / ".sitegrab").write_text(json.dumps(marker), encoding="utf-8")
    kept_html = _page("Kept Page", "<p>Keepword sentence stays.</p>")
    gone_html = _page("Gone Page", "<p>Goneword sentence leaves.</p>")
    (site / "index.html").write_text(kept_html, encoding="utf-8")
    (site / "gone.html").write_text(gone_html, encoding="utf-8")
    combined = {}
    for rel, url, html in (("index.html", "https://failed.example/", kept_html),
                           ("gone.html", "https://failed.example/gone.html", gone_html)):
        combined[rel] = search_module._page_entry(
            search_module.extract_document(html), url)
    search_module._write_index_file(
        str(site / search_module.INDEX_NAME),
        search_module._build_index(combined))
    manifest = {"entries": {
        "https://failed.example/gone.html": {
            "local_path": "gone.html", "status": "failed"},
    }}
    (site / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    built = search_module.build_site_index(str(site))
    built_paths = [item.get("path") for item in built.get("pages") or []]
    index = search_module.SearchIndex(str(site))
    loaded = index.load()
    pruned_count = index.page_count()
    wrote = index.write(force=True)
    disk = search_module._read_index_file(str(site / search_module.INDEX_NAME)) or {}
    disk_paths = [item.get("path") for item in disk.get("pages") or []]
    if not check("a page marked gone is dropped from both Update and Rebuild indexes",
                 loaded is True and built_paths == ["index.html"]
                 and pruned_count == 1 and wrote is True
                 and disk_paths == ["index.html"]
                 and "goneword" not in (disk.get("words") or {})
                 and "keepword" in (disk.get("words") or {}),
                 repr((loaded, built_paths, pruned_count, wrote, disk_paths))[:300]):
        failures.append("library failed page rule")
    return failures


def _check_lazy_build_race(tmp, check):
    failures = []
    root = tmp / "race-root"
    site = root / "race-site"
    site.mkdir(parents=True, exist_ok=True)
    (site / ".sitegrab").write_text(json.dumps({
        "url": "https://race.example/", "start": "index.html", "paths": {},
    }), encoding="utf-8")
    old_html = _page("Old Race Page", "<p>Oldword is here.</p>")
    new_html = _page("New Race Page", "<p>Newword is here.</p>")
    (site / "index.html").write_text(old_html, encoding="utf-8")
    app = webui_module.App(str(root), "",
                           settings_path=str(tmp / "race-preferences.json"))
    started = threading.Event()
    release = threading.Event()
    real_build = search_module.build_site_index
    held = {}
    threads = []

    def paused_build(site_dir):
        data = real_build(site_dir)
        started.set()
        release.wait(5)
        return data

    try:
        search_module.build_site_index = paused_build

        def search_old():
            try:
                held["old"] = app.search_library({"query": "oldword"})
            except Exception as exc:
                held["error"] = exc

        searcher = threading.Thread(target=search_old)
        threads.append(searcher)
        searcher.start()
        if not started.wait(5):
            held["started"] = False
        else:
            held["started"] = True
            (site / "index.html").write_text(new_html, encoding="utf-8")
            writer = search_module.SearchIndex(str(site))
            writer._last_write = time.monotonic()
            writer.update("index.html", "https://race.example/", new_html)
            writer_thread = threading.Thread(
                target=lambda: writer.write(force=True))
            threads.append(writer_thread)
            writer_thread.start()
            time.sleep(0.1)
            release.set()
            searcher.join(timeout=10)
            writer_thread.join(timeout=10)
            fresh = app.search_library({"query": "newword"})
            stale = app.search_library({"query": "oldword"})
            disk = search_module._read_index_file(
                str(site / search_module.INDEX_NAME)) or {}
            excerpt_ok = any(
                part.get("mark")
                and str(part.get("text") or "").lower() == "newword"
                for part in (fresh.get("results") or [{}])[0]
                .get("excerpt_parts") or [])
            if not check("a slow first search cannot overwrite a download's fresh index",
                         held.get("started") is True
                         and (held.get("old") or {}).get("total") == 1
                         and fresh.get("total") == 1
                         and fresh["results"][0]["page"] == "index.html"
                         and excerpt_ok and stale.get("total") == 0
                         and "newword" in (disk.get("words") or {})
                         and "oldword" not in (disk.get("words") or {}),
                         repr((held.get("old"), held.get("error"),
                               fresh.get("total"), stale.get("total"),
                               sorted((disk.get("words") or {}).keys())))[:320]):
                failures.append("library lazy build race")
    finally:
        release.set()
        search_module.build_site_index = real_build
        for thread in threads:
            thread.join(timeout=5)
        app.close_viewers()
    return failures


def run(tmp, check):
    failures = []
    failures.extend(_check_index_unit(tmp, check))
    failures.extend(_check_library_flow(tmp, check))
    failures.extend(_check_failed_pages(tmp, check))
    failures.extend(_check_lazy_build_race(tmp, check))
    return failures
