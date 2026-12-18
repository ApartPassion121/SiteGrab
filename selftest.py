#!/usr/bin/env python3
"""Self-test for SiteGrab.

Starts a small website on this Mac, mirrors it, and checks the result.
Run it with: python3 selftest.py
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import html
import http.client
import json
import re
import socket
import zlib
import os
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import posixpath
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from sitegrab import cli as cli_module  # noqa: E402
from sitegrab import compression as compression_module  # noqa: E402
from sitegrab import engine as engine_module  # noqa: E402
from sitegrab import paths as paths_module  # noqa: E402
from sitegrab import preferences as preferences_module  # noqa: E402
from sitegrab import java_runner, interactive, rewrite, tls  # noqa: E402
from sitegrab import ai as ai_module  # noqa: E402
from sitegrab import code_runner as code_runner_module  # noqa: E402
from sitegrab import search as search_module  # noqa: E402
from sitegrab import serve as serve_module  # noqa: E402
from sitegrab import servers as servers_module  # noqa: E402
from sitegrab import webui as webui_module  # noqa: E402
from sitegrab.engine import Crawler, Options  # noqa: E402
from sitegrab.serve import start_viewer, stop_viewer  # noqa: E402
from tests import (macapp_checks, release_checks, render_checks as render_mode_checks,
                   tls_checks, webui_checks)  # noqa: E402
from tests.support import check  # noqa: E402

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAE"
    "hQGAhKmMIQAAAABJRU5ErkJggg=="
)

INDEX = b"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<base href="/">
<title>Test home</title>
<link rel="stylesheet" href="style.css">
<link rel="stylesheet" href="Case.css">
<link rel="stylesheet" href="case.css">
<style>.hero { background: url("img/style.png"); } :root { --test-image: url("img/bg.png"); }</style>
</head>
<body>
<h1>Test home</h1>
<a href="about/">About</a>
<a href="blog/post.html#top">Blog post</a>
<a href="?page=2">Page two</a>
<a href="latin.html">Latin page</a>
<a href="download.pdf">PDF</a>
<a href="https://example.org/offsite">Offsite</a>
<a href="missing.html">Broken link</a>
<a href="secret/page.html">Secret</a>
<a href="first.html">First page</a>
<a href="manifest.json">Manifest page</a>
<a href="Case.html">Upper case page</a>
<a href="case.html">Lower case page</a>
<a href="jsapp.html">JS app</a>
<a href="jsbase.html">Base app</a>
<a href="jsabs.html">Absolute JS app</a>
<a href="jspath.html">Script paths app</a>
<a href="lazy.html">Lazy media</a>
<a href="panel.html">Script panel</a>
<a href="redir">Redirecting page</a>
<a href="same">Same page</a>
<a href="same.html">Same page with extension</a>
<img src="img/pic.png" srcset="img/pic.png 1x, img/pic.png 1.5x, img/big.png 2x" alt="pic">
<div style="background-image:url('img/bg.png')">square</div>
</body>
</html>
"""

ABOUT = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>About</title></head>
<body>
<a href="../">Home</a>
<a href="/blog/post.html">Post</a>
<img src="../img/pic.png" alt="pic">
</body>
</html>
"""

ABOUT_UPDATED = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>About</title></head>
<body>
<a href="../">Home</a>
<p>Updated about page</p>
</body>
</html>
"""

MANIFEST_PAGE = b'<html><head><meta charset="utf-8"><title>Manifest</title></head><body>Manifest page</body></html>'

POST = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Post</title></head>
<body>
<a href="/">Home</a>
<a href="post.html#top">Top</a>
<p>Hello.</p>
</body>
</html>
"""

LATIN = """<!doctype html>
<html lang="fr">
<head><meta charset="iso-8859-1"><title>Café</title></head>
<body><p>Café crème</p></body>
</html>
""".encode("iso-8859-1")

SITEMAP_INDEX = b"""<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>{{origin}}sitemap-pages.xml</loc></sitemap>
  <sitemap><loc>{{origin}}sitemap-extra.xml</loc></sitemap>
  <sitemap><loc>{{origin}}sitemap-gz.xml.gz</loc></sitemap>
  <sitemap><loc>{{origin}}sitemap-bom.xml</loc></sitemap>
  <sitemap><loc>{{origin}}sitemap-bad.xml</loc></sitemap>
  <sitemap><loc>{{origin}}sitemap-missing.xml</loc></sitemap>
</sitemapindex>
"""
SITEMAP_PAGES = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{{origin}}unlinked.html</loc></url>
  <url><loc>{{origin}}about/</loc></url>
  <url><loc>{{origin}}secret/page.html</loc></url>
  <url><loc>{{origin}}download.pdf</loc></url>
  <url><loc>{{origin}}only-sitemap.pdf</loc></url>
  <url><loc>https://example.org/offsite-sitemap</loc></url>
</urlset>
"""
SITEMAP_EXTRA = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{{origin}}sitemap-extra.html</loc></url>
</urlset>
"""
SITEMAP_DEFAULT = b"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{{origin}}from-default-sitemap.html</loc></url>
</urlset>
"""
SITEMAP_GZ = gzip.compress(
    b'<?xml version="1.0" encoding="UTF-8"?>'
    b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
    b'<url><loc>/from-gzip-sitemap.html</loc></url></urlset>')
GZIP_SITEMAP_PAGE = b'<html><head><meta charset="utf-8"><title>Gzip sitemap</title></head><body>Gzip sitemap</body></html>'
SITEMAP_BOM = (b"\xef\xbb\xbf"
               b'<?xml version="1.0" encoding="UTF-8"?>'
               b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               b'<url><loc>/from-bom-sitemap.html</loc></url></urlset>')
SITEMAP_BAD = b'<?xml version="1.0"?><urlset><url><loc>/bad.html</loc>'
BOM_SITEMAP_PAGE = b'<html><head><meta charset="utf-8"><title>BOM sitemap</title></head><body>BOM</body></html>'
UNLINKED_PAGE = b"""<html><head><meta charset="utf-8"><title>Unlinked</title></head>
<body><a href="sitemap-child.html">Child</a></body></html>"""
SITEMAP_CHILD = b'<html><head><meta charset="utf-8"><title>Child</title></head><body>Child</body></html>'
SITEMAP_EXTRA_PAGE = b'<html><head><meta charset="utf-8"><title>Extra sitemap</title></head><body>Extra</body></html>'
DEFAULT_SITEMAP_PAGE = b'<html><head><meta charset="utf-8"><title>Default sitemap</title></head><body>Default</body></html>'
PLAIN_PAGE = b'<html><head><meta charset="utf-8"><title>Plain</title></head><body>Plain</body></html>'
FLAKY_START = (b'<html><head><meta charset="utf-8"><title>Flaky start</title></head>'
               b'<body><a href="/flaky.html">Flaky</a></body></html>')
FLAKY_PAGE = (b'<html><head><meta charset="utf-8"><title>Flaky</title></head>'
              b'<body>Flaky page</body></html>')
RETRY_PAGE = (b'<html><head><meta charset="utf-8"><title>Retry</title></head>'
              b'<body>Retry page</body></html>')
BLOCKED_PAGE = (b'<html><head><meta charset="utf-8"><title>Blocked</title></head>'
                b'<body>Blocked page<script src="/blocked.js"></script></body></html>')
BLOCKED_ASSET = b'window.blocked = true;'
LIMITED_PAGE = (b'<html><head><meta charset="utf-8"><title>Limited</title></head>'
                b'<body>Limited page</body></html>')
UNSAFE_LINK_PAGE = (b'<html><head><meta charset="utf-8"><title>Unsafe link</title></head>'
                    b'<body><a href="/api/data.json">API data</a></body></html>')

STYLE = b"""@import "extra.css";
body { background: url("img/bg.png"); }
"""

EXTRA = b"""@font-face { font-family: Test; src: url(fonts/f.ttf) format("truetype"); }
:root { --extra-image: url("img/pic.png"); }
"""

ROBOTS = b"User-agent: *\nDisallow: /secret\nSitemap: /sitemap-index.xml\n"

GZIP_PAGE = b"<!doctype html><html><head><meta charset=\"utf-8\"><title>Gzip</title></head><body><p>Gzip text ready</p></body></html>"
DEFLATE_PAGE = b"<!doctype html><html><head><meta charset=\"utf-8\"><title>Deflate</title></head><body><p>Deflate text ready</p></body></html>"
WEIRD_PAGE = b"<!doctype html><html><head><meta charset=\"utf-8\"><title>Weird</title></head><body><p>Weird text</p></body></html>"
BOMB_PAGE = (b"<!doctype html><html><body>" + b"A" * (2 * 1024 * 1024)
             + b"</body></html>")
# Real Brotli and Zstandard streams of small HTML pages, made once by the
# brotli and zstd commands, so the test does not need a compressor.
BROTLI_PAGE = base64.b64decode(
    "ocADAGNxYMekgQ8VV62vX97g5BSPUIaR0ZVPWfP4pLFxygXMtTD0dsLv87uNTccSVKRWp4kFDqXB6ed+rwXdiSTz2tBeFsj4"
)
ZSTD_PAGE = base64.b64decode(
    "KLUv/SR13QIAckUSF4CpbcAxUdGMF3+3WSZylBNvsaFZRhQEaM7LnTGdl+Yqe2JvybgUFc5nfUHANT/cOAQBwxFj8C1UFmL5PUbNNZrzYpvWCVKAAwUAgZr185qpBv7LeJKVJXDsnv4="
)
ENCODED_ROUTES = {
    "/gzip.html": ("gzip", gzip.compress(GZIP_PAGE)),
    "/deflate.html": ("deflate", zlib.compress(DEFLATE_PAGE)),
    "/br.html": ("br", BROTLI_PAGE),
    "/zstd.html": ("zstd", ZSTD_PAGE),
    "/weird.html": ("x-sitegrab", WEIRD_PAGE),
    "/twolayer.html": ("br, gzip", gzip.compress(BROTLI_PAGE)),
    "/bomb.html": ("gzip", gzip.compress(BOMB_PAGE)),
    "/bad-gzip.html": ("gzip", b"this is not gzip data"),
    "/bad-br.html": ("br", b"this is not brotli data"),
    "/bad-zstd.html": ("zstd", b"this is not zstandard data"),
}

SLOW_START = b'<html><head><meta charset="utf-8"></head><body><a href="slow.html">Slow</a></body></html>'
SLOW = b'<html><head><meta charset="utf-8"></head><body>Slow page</body></html>'
FIRST = b'<html><head><meta charset="utf-8"><title>First</title></head><body><a href="target.html">Target</a></body></html>'
TARGET = b'<html><head><meta charset="utf-8"><title>Target</title></head><body><a href="../">Home</a></body></html>'
SAME_A = b'<html><head><meta charset="utf-8"><title>Same A</title></head><body>A</body></html>'
SAME_B = b'<html><head><meta charset="utf-8"><title>Same B</title></head><body>B</body></html>'
CASE_UPPER = (b'<html><head><meta charset="utf-8"><title>Upper</title></head>'
              b'<body>Upper case page</body></html>')
CASE_LOWER = (b'<html><head><meta charset="utf-8"><title>Lower</title></head>'
              b'<body>Lower case page</body></html>')
CASE_CSS_UPPER = b'body { color: red; }'
CASE_CSS_LOWER = b'body { color: blue; }'
PARALLEL_START = (b'<html><head><meta charset="utf-8"><title>Parallel</title></head>'
                  b'<body><a href="case-a.html">A</a><a href="case-b.html">B</a>'
                  b'</body></html>')
CASE_LINK_A = (b'<html><head><meta charset="utf-8"><title>Case A</title></head>'
               b'<body><a href="Pair.html">Upper pair link</a></body></html>')
CASE_LINK_B = (b'<html><head><meta charset="utf-8"><title>Case B</title></head>'
               b'<body><a href="pair.html">Lower pair link</a></body></html>')
PAIR_UPPER = (b'<html><head><meta charset="utf-8"><title>Pair upper</title></head>'
              b'<body>Upper pair</body></html>')
PAIR_LOWER = (b'<html><head><meta charset="utf-8"><title>Pair lower</title></head>'
              b'<body>Lower pair</body></html>')

JS_APP = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>JS app</title></head>
<body>
<div id="out">waiting</div>
<script type="importmap">{"imports": {"lib": "./js/lib.js"}}</script>
<script type="module">
import { value } from "lib";
import { helper } from "./js/helper.js";
fetch("data/info.json?v=2").then((r) => r.json()).then((data) => {
  document.getElementById("out").textContent = helper + value + data.answer;
});
</script>
</body>
</html>
"""
JS_LIB = b"export { helper } from './helper.js';\nexport const value = 42;\n"
JS_HELPER = b"export const helper = 'answer:' ;\n// Example only, not a file: img/comment.png\n"
JS_INFO = b'{"answer": 7}\n'
JS_ABS_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Absolute JS app</title></head>
<body><a href="/">Home</a><script src="jsabs.js"></script></body>
</html>
"""
JS_ABS_SCRIPT = (b'fetch("{{origin}}data/abs.json");\n'
                 b'var aboutPage = "{{origin}}about/";\n'
                 b'var blogPost = "{{origin}}blog/post.html";\n')
JS_ABS_DATA = b'{"ok": true}\n'
JS_PATH_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Script paths</title></head>
<body>
<a href="about/">About</a>
<script>
  window.paths = {
    about: '{{origin}}about/',
    alt: '{{origin}}about',
    post: '{{origin}}blog/post.html',
    data: '{{origin}}data/latin.json',
    home: '{{origin}}',
  };
  fetch(window.paths.data);
</script>
</body>
</html>
"""
LATIN_JSON = '{"name": "caf\xe9", "page": "{{origin}}about/"}\n'.encode("iso-8859-1")
LAZY = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Lazy media</title></head>
<body>
<video src="media/clip.mp4" data-poster="media/poster.png" controls></video>
<iframe data-src="frame.html" title="frame"></iframe>
<div data-bg="img/bg.png" data-color="#eee">box</div>
<div data-bg="/" data-lazy="true">not a file</div>
</body>
</html>
"""
FRAME = b'<html><head><meta charset="utf-8"><title>Frame</title></head><body>Frame</body></html>'
SCRIPT_PANEL = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Script panel</title></head>
<body>
<div id="out">hidden</div>
<script>
  window.paths = { info: '{{origin}}data-panel', logout: '{{origin}}logout' };
  fetch(window.paths.info).then((r) => r.text()).then((text) => {
    document.getElementById('out').innerHTML = text;
  });
</script>
</body>
</html>
"""
DATA_PANEL = b'<p>Panel text ready</p><a href="deep.html">Deep</a><img src="panel.png">'
_MANY_ITEMS = b", ".join(
    b"%d: '{{origin}}extra/%d'" % (number, number) for number in range(1, 46))
MANY_PAGE = (b"<!doctype html>\n<html lang=\"en\">\n<head><meta charset=\"utf-8\">"
             b"<title>Many</title></head>\n<body>\n<script>\n  window.paths = {"
             + _MANY_ITEMS
             + b"};\n</script>\n</body>\n</html>\n")
EXTRA_PAGE = b'<html><head><meta charset="utf-8"><title>Extra</title></head><body>Extra</body></html>'
BUILD_ROUTE_PAGE = (b'<html><head><meta charset="utf-8"><title>Build route</title>'
                    b'</head><body>Route page</body></html>')
BUILD_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Build map</title>
<script src="/_next/static/testbuild/_buildManifest.js"></script>
<script src="assets/js/routes.test.js"></script>
</head>
<body>
<script id="__NEXT_DATA__" type="application/json">{"buildId":"testbuild","page":"/"}</script>
<p>Build map ready</p>
</body>
</html>
"""
BUILD_MANIFEST_JS = b"""self.__BUILD_MANIFEST = {
  "/buildmap/": ["static/chunks/pages/buildmap.js"],
  "/buildmap/next-page": ["static/chunks/pages/next-page.js"],
  "/buildmap/next/second": ["static/chunks/pages/next-second.js"],
  "/buildmap/next/[slug]": ["static/chunks/pages/slug.js"],
  "/buildmap/404": ["static/chunks/pages/404.js"]
};
self.__BUILD_MANIFEST.sortedPages = [
  "/buildmap/next-page",
  "/buildmap/next/second"
];
"""
BUILD_SSG_JS = (b'self.__SSG_MANIFEST = new Set(["/buildmap/next-page", '
                b'"/buildmap/next/second"]);\n'
                b'self.__SSG_MANIFEST_CB = function () {};\n')
BUILD_ROUTES_JS = b"""window.__ROUTES = {
  "/buildmap/docusaurus-page": "docusaurus-chunk",
  "/buildmap/404": "error-chunk",
  "/buildmap/docs/[slug]": "doc-chunk",
  "/bg-image.png": "asset-chunk"
};
"""
BUILD_SEARCH_INDEX = b"""[
  {"url": "/buildmap/search-page", "title": "Search one", "content": "plain words"},
  {"url": "/buildmap/search-page2", "title": "Search two", "content": "/content-not-a-route"},
  {"u": "/buildmap/search-u-page", "t": "Compact search"},
  {"url": "/", "title": "Home"},
  {"url": "/secret/build-manifest-route", "title": "Robots"},
  {"url": "/buildmap/search-page?x=1", "title": "Query", "content": "no"},
  {"url": "/buildmap/search-page#frag", "title": "Fragment", "content": "no"},
  {"url": "https://offsite.invalid/offsite-manifest", "title": "Off site", "content": "no"}
]
"""
BUILD_VITE = b"""{
  "index.html": {"file": "assets/index.js", "src": "index.html", "isEntry": true},
  "vite-page/index.html": {"file": "assets/vite-page.js", "src": "vite-page/index.html", "isEntry": true},
  "vite-page/extra.js": {"file": "assets/vite-extra.js", "src": "vite-page/extra.js"}
}
"""
BUILD_HASHMAP = b"""{
  "index.md": "aaaa",
  "hash-page/index.md": "bbbb",
  "hash-page/intro.md": "cccc"
}
"""
BUILD_SITEMAP_JSON = b'{"pages": [{"loc": "/buildmap/sitemap-json-page"}]}\n'
PARSER_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Parser</title>
<link rel="stylesheet" href="parser.css"></head>
<body>
<script>
// fetch("/comment-only.png") is only a comment.
/* import("/block-comment.js"); is also only a comment. */
const pattern = /\\.logo\\.js/;
const label = ".logo.js";
const words = "a string with no path";
const folder = "models";
const folder2 = "assets";
const folder3 = "static";
const folder4 = "api/";
const folder5 = "some/dir/";
const bareScript = "logo.js";
const modulePath = "./parser-module.js";
const dataPath = `/parser-data.json?v=1`;
const dynamicPath = `/parser-${label}.png`;
import("./parser-import.js");
</script>
<script type="module">import "./parser-static.js";</script>
</body>
</html>
"""
PARSER_CSS = b"""@import "extra.css";
/* url("comment-only.png") is only a comment. */
.a { content: "logo.js"; }
.b { background-image: url("img/pic.png"); }
.c { --pic: "a;b" url("img/custom.png"); }
.d { background: image-set("img/set.png" 1x); }
.e { background: url("img/es\\63 ape.png"); }
@font-face { font-family: P; src: url("fonts/p.woff2") format("woff2"); }
"""
PARSER_MODULE = b"export const parser = true;\n"
PARSER_DATA = b'{"parser": true}\n'
DEEP_CSS_START = (b'<html><head><meta charset="utf-8"><title>Deep CSS</title>'
                  b'<link rel="stylesheet" href="deepcss/1.css"></head>'
                  b'<body>Deep CSS</body></html>')
RENDER_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Rendered page</title>
<link rel="stylesheet" href="render.css"></head>
<body>
<h1>Render test</h1>
<div id="out">waiting</div>
<img id="pic" alt="">
<script>
fetch('data/render.json').then(function (r) { return r.json(); }).then(function (data) {
  document.getElementById('out').textContent = data.text;
  var img = new Image();
  img.onload = function () { document.getElementById('pic').src = 'img/render.png'; };
  img.src = 'img/render.png';
});
</script>
</body>
</html>
"""
SCROLL_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Scroll page</title>
<style>body { margin: 0; } .spacer { height: 2400px; }</style></head>
<body>
<h1>Scroll test</h1>
<div class="spacer">Top content</div>
<div id="more">Before scroll</div>
<script>
var loading = false;
function loadMore() {
  if (loading) { return; }
  if (window.innerHeight + window.scrollY < document.documentElement.scrollHeight - 150) { return; }
  loading = true;
  fetch('data/scroll.json').then(function (r) { return r.json(); }).then(function (data) {
    document.getElementById('more').textContent = data.text;
    var img = document.createElement('img');
    img.id = 'scroll-pic';
    img.src = 'img/scroll.png';
    document.body.appendChild(img);
  });
}
window.addEventListener('scroll', loadMore);
window.addEventListener('resize', loadMore);
</script>
</body>
</html>
"""
SCROLL_DATA = b'{"text": "Text loaded on scroll"}\n'
STOCK_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Stock page</title>
<link rel="stylesheet" href="/completion.css"></head>
<body>
<h1>Stock page</h1>
<p id="price">Loading price...</p>
<script>
const symbol = "ABC";
fetch("https://quotes.example/api/stock?symbol=" + symbol)
  .then((r) => r.json())
  .then((data) => { document.getElementById("price").textContent = data.price; });
</script>
</body>
</html>
"""
STOCK_CSS = b"h1 { color: #245; }\n"
SEARCH_PAGE = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Searchable Atlas</title>
<meta http-equiv="Content-Security-Policy" content="script-src 'nonce-abc'; connect-src 'none'">
<style>.styletoken { color: red; }</style></head>
<body>
<h1>Quiet harbor notes</h1>
<p>Oranges and lanterns by the river.</p>
<p>离线搜索测试。</p>
<a href="about/">About</a>
<script>var scripttoken = "functionhidden"; var tricky = '</body>';</script>
</body>
</html>
""".encode("utf-8")
SEARCH_PAGE_UPDATED = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Updated Atlas</title></head>
<body><p>New lanterns and comets.</p></body>
</html>
"""
SCROLL_ENDLESS = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Endless scroll</title>
<style>body { margin: 0; } div.part { height: 1600px; }</style></head>
<body>
<h1 id="top">Infinite scroll start</h1>
<div id="feed" style="height: 2400px"></div>
<script>
window.addEventListener('scroll', function () {
  if (window.innerHeight + window.scrollY < document.documentElement.scrollHeight - 100) { return; }
  var part = document.createElement('div');
  part.className = 'part';
  part.textContent = 'More from endless scroll';
  document.body.appendChild(part);
});
</script>
</body>
</html>
"""
HASH_APP = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Hash app</title>
<link rel="stylesheet" href="hash.css"></head>
<body>
<nav>
<a href="#/docs/page">Docs</a>
<a href="/hashapp.html#/guide">Guide</a>
<a href="#section">Section</a>
</nav>
<main id="out">home</main>
<p id="section">Anchor</p>
<script>
function paint() {
  var key = location.hash || '#/';
  var out = document.getElementById('out');
  if (key === '#/') {
    out.innerHTML = '<h1>Home page</h1>';
  } else if (key === '#/docs/page') {
    out.innerHTML = '<h1>Documentation page</h1>'
      + '<a id="next" href="#/docs/next">Next page</a>'
      + '<img id="hashpic" src="hash-img.png" alt="Hash picture">';
  } else if (key === '#/docs/next') {
    out.innerHTML = '<h1>Next docs page</h1>';
  } else if (key === '#/guide') {
    out.innerHTML = '<h1>Guide page</h1>';
  } else {
    out.textContent = 'Missing page';
  }
}
paint();
</script>
</body>
</html>
"""
HASH_CSS = b"body { color: #234; }\n"
ALIAS_PAGE = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Alias page</title></head>
<body><a href="#/page.html">Same name route</a><div id="out">HOME CONTENT</div>
<script>
var key = location.hash || '#/';
document.getElementById('out').textContent =
  key === '#/page.html' ? 'ROUTE CONTENT' : 'HOME CONTENT';
</script>
</body></html>
"""
RENDER_CSS = b"body { background: url('img/render-bg.png'); }\n"
RENDER_DATA = b'{"text": "Text from the browser"}\n'
MEMBER_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Member</title></head>
<body><p>Member text</p></body>
</html>
"""
RECEIPT_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Receipt 42</title>
<link rel="modulepreload" href="/app.js"></head>
<body>
<h1>Receipt 42</h1>
<p id="live">Waiting for live data</p>
<img src="/img/pic.png" alt="receipt mark">
<a id="next" href="/next-page.html">Next page</a>
<form id="pay" action="/pay" method="post">
  <input id="card" name="card" value="4242">
  <button id="send" type="submit">Pay now</button>
</form>
<button id="outside" onclick="alert('no')">Do a thing</button>
<script>
document.getElementById('live').textContent = 'Live data loaded';
document.addEventListener('click', function (event) { event.preventDefault(); });
</script>
</body>
</html>
"""
POST_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Post</title></head>
<body>
<form id="f" action="/posted" method="post"><input name="a" value="1"></form>
<script>document.getElementById('f').submit();</script>
</body>
</html>
"""
STORED_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Stored</title></head>
<body>
<div id="out">none</div>
<script>
document.getElementById('out').textContent =
  'stored:' + (localStorage.getItem('token') || 'missing');
</script>
</body>
</html>
"""
INTERACTIVE_PAGE = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>monkeyTrouble</title></head>
<body>
<h1>monkeyTrouble</h1>
<p>We have two monkeys.</p>
monkeyTrouble(true, true) &rarr; true<br>
monkeyTrouble(false, false) &rarr; true<br>
monkeyTrouble(true, false) &rarr; false
<form name=codeform>
<div id='ace_div'>public boolean monkeyTrouble(boolean aSmile, boolean bSmile) {
  
}
</div>
<input type=hidden name=id value="p123">
<input type=hidden name=cuname value='tester'>
<input type=hidden name=owner value=''>
</form>
<button class=go>Go</button>
<div id=results></div>
<script src='/challenge.js' type='text/javascript'></script>
</body>
</html>
"""
CHALLENGE_JS = b"""var re = new XMLHttpRequest();
function sendCodeAce() {
  var data = 'id=' + encodeURIComponent(document.codeform.id.value) +
    '&code=' + encodeURIComponent(document.ace_editor.getValue());
  re.open("POST", '/run', true);
  re.setRequestHeader("Content-type", "application/x-www-form-urlencoded");
  re.send(data);
}
"""

JS_BASE_APP = b"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Base app</title></head>
<body>
<script>window.assetBase = '{{base}}static/';</script>
<script type="module">
const model = 'models/tiny.glb';
fetch(window.assetBase + model);
</script>
</body>
</html>
"""


def routes():
    table = {
        "/": ("text/html; charset=utf-8", INDEX),
        "/index.html": ("text/html; charset=utf-8", INDEX),
        "/about/": ("text/html; charset=utf-8", ABOUT),
        "/about/index.html": ("text/html; charset=utf-8", ABOUT),
        "/manifest.json": ("text/html; charset=utf-8", MANIFEST_PAGE),
        "/blog/post.html": ("text/html; charset=utf-8", POST),
        "/latin.html": ("text/html; charset=iso-8859-1", LATIN),
        "/style.css": ("text/css", STYLE),
        "/extra.css": ("text/css", EXTRA),
        "/img/pic.png": ("image/png", PNG),
        "/img/big.png": ("image/png", PNG),
        "/img/bg.png": ("image/png", PNG),
        "/img/style.png": ("image/png", PNG),
        "/img/custom.png": ("image/png", PNG),
        "/img/set.png": ("image/png", PNG),
        "/img/escape.png": ("image/png", PNG),
        "/fonts/f.ttf": ("font/ttf", b"\x00\x01\x00\x00fake-font-data"),
        "/fonts/p.woff2": ("font/woff2", b"wOF2fake-font-data"),
        "/download.pdf": ("application/pdf", b"%PDF-1.4 fake pdf"),
        "/secret/page.html": ("text/html; charset=utf-8",
                              b"<html><head><title>Secret</title></head><body>Secret</body></html>"),
        "/slowstart.html": ("text/html; charset=utf-8", SLOW_START),
        "/slow.html": ("text/html; charset=utf-8", SLOW),
        "/first.html": ("text/html; charset=utf-8", FIRST),
        "/target.html": ("text/html; charset=utf-8", TARGET),
        "/jsapp.html": ("text/html; charset=utf-8", JS_APP),
        "/jsbase.html": ("text/html; charset=utf-8", JS_BASE_APP),
        "/jsabs.html": ("text/html; charset=utf-8", JS_ABS_PAGE),
        "/jspath.html": ("text/html; charset=utf-8", JS_PATH_PAGE),
        "/lazy.html": ("text/html; charset=utf-8", LAZY),
        "/frame.html": ("text/html; charset=utf-8", FRAME),
        "/panel.html": ("text/html; charset=utf-8", SCRIPT_PANEL),
        "/many.html": ("text/html; charset=utf-8", MANY_PAGE),
        "/data-panel": ("text/html; charset=utf-8", DATA_PANEL),
        "/deep.html": ("text/html; charset=utf-8", FRAME),
        "/logout": ("text/html; charset=utf-8", FRAME),
        "/panel.png": ("image/png", PNG),
        "/media/clip.mp4": ("video/mp4", b"\x00\x00\x00\x18ftypmp42fake-video"),
        "/media/poster.png": ("image/png", PNG),
        "/rendered.html": ("text/html; charset=utf-8", RENDER_PAGE),
        "/completion.html": ("text/html; charset=utf-8", STOCK_PAGE),
        "/completion.css": ("text/css", STOCK_CSS),
        "/scroll.html": ("text/html; charset=utf-8", SCROLL_PAGE),
        "/scroll-endless.html": ("text/html; charset=utf-8", SCROLL_ENDLESS),
        "/searchable.html": ("text/html; charset=utf-8", SEARCH_PAGE),
        "/data/scroll.json": ("application/json", SCROLL_DATA),
        "/img/scroll.png": ("image/png", PNG),
        "/hashapp.html": ("text/html; charset=utf-8", HASH_APP),
        "/hash.css": ("text/css", HASH_CSS),
        "/hash-img.png": ("image/png", PNG),
        "/docs/page.html": ("text/html; charset=utf-8", ALIAS_PAGE),
        "/render.css": ("text/css", RENDER_CSS),
        "/data/render.json": ("application/json", RENDER_DATA),
        "/img/render.png": ("image/png", PNG),
        "/img/render-bg.png": ("image/png", PNG),
        "/member.html": ("text/html; charset=utf-8", MEMBER_PAGE),
        "/receipt.html": ("text/html; charset=utf-8", RECEIPT_PAGE),
        "/app.js": ("text/javascript; charset=utf-8", b"window.liveData = 1;\n"),
        "/post.html": ("text/html; charset=utf-8", POST_PAGE),
        "/stored.html": ("text/html; charset=utf-8", STORED_PAGE),
        "/monkey.html": ("text/html; charset=utf-8", INTERACTIVE_PAGE),
        "/challenge.js": ("text/javascript; charset=utf-8", CHALLENGE_JS),
        "/jsabs.js": ("text/javascript", JS_ABS_SCRIPT),
        "/data/abs.json": ("application/json", JS_ABS_DATA),
        "/data/latin.json": ("application/json; charset=iso-8859-1", LATIN_JSON),
        "/js/lib.js": ("text/javascript", JS_LIB),
        "/js/helper.js": ("text/javascript", JS_HELPER),
        "/data/info.json": ("application/json", JS_INFO),
        "/static/models/tiny.glb": ("model/gltf-binary", b"glTF tiny model"),
        "/same": ("text/html; charset=utf-8", SAME_A),
        "/same.html": ("text/html; charset=utf-8", SAME_B),
        "/Case.html": ("text/html; charset=utf-8", CASE_UPPER),
        "/case.html": ("text/html; charset=utf-8", CASE_LOWER),
        "/Case.css": ("text/css", CASE_CSS_UPPER),
        "/case.css": ("text/css", CASE_CSS_LOWER),
        "/parallel.html": ("text/html; charset=utf-8", PARALLEL_START),
        "/case-a.html": ("text/html; charset=utf-8", CASE_LINK_A),
        "/case-b.html": ("text/html; charset=utf-8", CASE_LINK_B),
        "/Pair.html": ("text/html; charset=utf-8", PAIR_UPPER),
        "/pair.html": ("text/html; charset=utf-8", PAIR_LOWER),
        "/robots.txt": ("text/plain", ROBOTS),
        "/sitemap.xml": ("application/xml; charset=utf-8", SITEMAP_DEFAULT),
        "/sitemap-index.xml": ("application/xml; charset=utf-8", SITEMAP_INDEX),
        "/sitemap-pages.xml": ("application/xml; charset=utf-8", SITEMAP_PAGES),
        "/sitemap-extra.xml": ("application/xml; charset=utf-8", SITEMAP_EXTRA),
        "/sitemap-gz.xml.gz": ("application/gzip", SITEMAP_GZ),
        "/from-gzip-sitemap.html": ("text/html; charset=utf-8", GZIP_SITEMAP_PAGE),
        "/sitemap-bom.xml": ("application/xml; charset=utf-8", SITEMAP_BOM),
        "/sitemap-bad.xml": ("application/xml; charset=utf-8", SITEMAP_BAD),
        "/from-bom-sitemap.html": ("text/html; charset=utf-8", BOM_SITEMAP_PAGE),
        "/only-sitemap.pdf": ("application/pdf", b"%PDF-1.4 sitemap pdf"),
        "/unlinked.html": ("text/html; charset=utf-8", UNLINKED_PAGE),
        "/sitemap-child.html": ("text/html; charset=utf-8", SITEMAP_CHILD),
        "/sitemap-extra.html": ("text/html; charset=utf-8", SITEMAP_EXTRA_PAGE),
        "/from-default-sitemap.html": ("text/html; charset=utf-8", DEFAULT_SITEMAP_PAGE),
        "/plain.html": ("text/html; charset=utf-8", PLAIN_PAGE),
        "/buildmap/": ("text/html; charset=utf-8", BUILD_PAGE),
        "/buildmap/index.html": ("text/html; charset=utf-8", BUILD_PAGE),
        "/buildmap/next-page": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/next/second": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/search-page": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/search-page2": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/search-u-page": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/docusaurus-page": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/sitemap-json-page": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/vite-page/": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/hash-page/": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/hash-page/intro": ("text/html; charset=utf-8", BUILD_ROUTE_PAGE),
        "/buildmap/assets/js/routes.test.js": ("text/javascript", BUILD_ROUTES_JS),
        "/buildmap/search-index.json": ("application/json", BUILD_SEARCH_INDEX),
        "/buildmap/sitemap.json": ("application/json", BUILD_SITEMAP_JSON),
        "/buildmap/hashmap.json": ("application/json", BUILD_HASHMAP),
        "/buildmap/.vite/manifest.json": ("application/json", BUILD_VITE),
        "/_next/static/testbuild/_buildManifest.js": ("text/javascript", BUILD_MANIFEST_JS),
        "/_next/static/testbuild/_ssgManifest.js": ("text/javascript", BUILD_SSG_JS),
        "/flaky/": ("text/html; charset=utf-8", FLAKY_START),
        "/flaky.html": ("text/html; charset=utf-8", FLAKY_PAGE),
        "/retry.html": ("text/html; charset=utf-8", RETRY_PAGE),
        "/blocked.html": ("text/html; charset=utf-8", BLOCKED_PAGE),
        "/blocked.js": ("text/javascript", BLOCKED_ASSET),
        "/always-limited.html": ("text/html; charset=utf-8", LIMITED_PAGE),
        "/unsafe-link.html": ("text/html; charset=utf-8", UNSAFE_LINK_PAGE),
        "/parser.html": ("text/html; charset=utf-8", PARSER_PAGE),
        "/parser.css": ("text/css; charset=utf-8", PARSER_CSS),
        "/parser-module.js": ("text/javascript", PARSER_MODULE),
        "/parser-import.js": ("text/javascript", PARSER_MODULE),
        "/parser-static.js": ("text/javascript", PARSER_MODULE),
        "/parser-data.json": ("application/json", PARSER_DATA),
        "/deepcss.html": ("text/html; charset=utf-8", DEEP_CSS_START),
        "/deepcss/pic.png": ("image/png", PNG),
        "/relay-only.js": ("text/javascript; charset=utf-8",
                           b"window.sitegrabRelay = 'live';\n"),
        "/relay-alias.js": ("application/javascript",
                           b"window.sitegrabRelay = 'alias';\n"),
        "/relay-data.json": ("application/json", b'{"relay": "live"}\n'),
    }
    for number in range(1, 13):
        if number < 12:
            css = ('@import "/deepcss/%d.css";\n'
                   'body { background-image: url("pic.png"); }\n' % (number + 1))
        else:
            css = 'body { background-image: url("pic.png"); }\n'
        table["/deepcss/%d.css" % number] = ("text/css; charset=utf-8",
                                              css.encode("utf-8"))
    return table


ROUTES = routes()


class Handler(BaseHTTPRequestHandler):
    def _send_small(self, status, body, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        self.server.last_accept_encoding = self.headers.get("Accept-Encoding") or ""
        agent = self.headers.get("User-Agent") or ""
        accept = self.headers.get("Accept") or ""
        language = self.headers.get("Accept-Language") or ""
        referer = self.headers.get("Referer") or ""
        self.server.seen_user_agents.add(agent)
        self.server.seen_accepts.add(accept)
        self.server.seen_accept_languages.add(language)
        self.server.seen_referers.add(referer)
        if path == "/flaky.html" and getattr(self.server, "fail_flaky", False):
            body = b"<html><body><h1>Try later</h1></body></html>"
            self.send_response(500)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/retry.html":
            self.server.limited_hits = getattr(self.server, "limited_hits", 0) + 1
            if self.server.limited_hits == 1:
                self._send_small(429, b"Wait.", {"Retry-After": "0"})
                return
        if path == "/robots.txt":
            self.server.robots_hits = getattr(self.server, "robots_hits", 0) + 1
            if (getattr(self.server, "fail_robots", False)
                    and self.server.robots_hits == 1):
                self._send_small(429, b"Wait.", {"Retry-After": "0"})
                return
        if path == "/blocked-start/":
            self.server.blocked_start_hits = (
                getattr(self.server, "blocked_start_hits", 0) + 1)
            self._send_small(429, b"<title>Vercel Security Checkpoint</title>",
                             {"x-vercel-mitigated": "challenge"})
            return
        if path == "/manifest.json":
            self.server.manifest_hits = getattr(self.server, "manifest_hits", 0) + 1
        if path == "/api/data.json":
            self.server.api_hits = getattr(self.server, "api_hits", 0) + 1
            self._send_small(200, b'{"private": true}')
            return
        if path == "/always-limited.html":
            self.server.always_limited_hits = (
                getattr(self.server, "always_limited_hits", 0) + 1)
            self._send_small(429, b"Wait.", {"Retry-After": "0"})
            return
        if path == "/blocked.js":
            self.server.blocked_hits = getattr(self.server, "blocked_hits", 0) + 1
            self._send_small(429, b"<title>Vercel Security Checkpoint</title>",
                             {"x-vercel-mitigated": "challenge"})
            return
        if path == "/relay-sw.js":
            self.server.last_service_worker = self.headers.get("Service-Worker") or ""
            body = b"self.sitegrabRelay = 'sw';\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Service-Worker-Allowed", "/")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ENCODED_ROUTES:
            encoding, body = ENCODED_ROUTES[path]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Encoding", encoding)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ("/member.html", "/receipt.html") and "pass=yes" not in (self.headers.get("Cookie") or ""):
            body = b"<html><body><h1>No entry</h1></body></html>"
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/searchable.html" and getattr(self.server, "search_variant", False):
            self._send_small(200, SEARCH_PAGE_UPDATED)
            return
        if path == "/redir":
            self.send_response(302)
            self.send_header("Location", "/target.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/hashredirect.html":
            self.send_response(302)
            self.send_header("Location", "/hashapp.html")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/slow.html":
            time.sleep(1.5)
        if path == "/data/scroll.json":
            time.sleep(0.35)
        if path == "/":
            mime, body = ROUTES["/"]
        elif path in ("/jsbase.html", "/jsabs.js", "/jspath.html", "/data/latin.json",
                      "/panel.html", "/many.html", "/sitemap.xml",
                      "/sitemap-index.xml", "/sitemap-pages.xml",
                      "/sitemap-extra.xml"):
            mime, body = ROUTES[path]
            origin = "http://127.0.0.1:%d/" % self.server.server_address[1]
            marker = b"{{base}}" if path == "/jsbase.html" else b"{{origin}}"
            body = body.replace(marker, origin.encode("ascii"))
        elif path.startswith("/extra/"):
            mime, body = "text/html; charset=utf-8", EXTRA_PAGE
        elif path in ROUTES:
            mime, body = ROUTES[path]
        else:
            body = b"<html><body><h1>Not found</h1></body></html>"
            mime = "text/html; charset=utf-8"
            self.send_response(404)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        etag = '"%s"' % hashlib.md5(body).hexdigest()
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", "Wed, 01 Jan 2025 00:00:00 GMT")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.server.posts = getattr(self.server, "posts", 0) + 1
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(min(length, 1_000_000))
        body = b"posted"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def crawl(url, out_root, depth, overwrite=False, include=(), robots=True,
          render_js=False, render_scroll=False, cookies_file="", max_file_mb=200,
          sitemap=True, max_pages=40, user_agent="", interactive_mode=False,
          render_timeout=25, render_wait=0.7):
    events = []
    options = Options(
        out_root=str(out_root),
        depth=depth,
        max_pages=max_pages,
        max_files=200,
        max_file_mb=max_file_mb,
        threads=4,
        overwrite=overwrite,
        include=include,
        robots=robots,
        timeout=10,
        sitemap=sitemap,
        render_js=render_js,
        render_scroll=render_scroll,
        render_timeout=render_timeout,
        render_wait=render_wait,
        cookies_file=cookies_file,
        interactive=interactive_mode,
    )
    if user_agent:
        options.user_agent = user_agent
    crawler = Crawler(url, options, on_event=events.append)
    return crawler.run(), events


def saved_links(folder):
    """Every local link in the saved pages and styles, with its target."""
    files = [p for p in folder.rglob("*") if p.is_file() and p.suffix in (".html", ".htm", ".css")]
    for path in sorted(files):
        rel = path.relative_to(folder).as_posix()
        text = path.read_text("utf-8", errors="replace")
        if path.suffix == ".css":
            refs = rewrite.scan_css(text)
        else:
            refs = [ref for ref in rewrite.scan_html(text).refs if ref.kind != rewrite.BASE]
        for ref in refs:
            value = html.unescape(ref.value) if ref.escaped else ref.value
            value = value.strip()
            if not value or value.startswith("#"):
                continue
            if value.lower().startswith(("http:", "https:", "//", "data:", "mailto:",
                                         "javascript:", "tel:")):
                continue
            yield path, ref.kind, value


def link_problems(folder, allow_missing=()):
    problems = []
    for path, kind, value in saved_links(folder):
        rel = path.relative_to(folder).as_posix()
        target = unquote(value.split("#", 1)[0].split("?", 1)[0])
        if not target:
            continue
        if target.startswith("/"):
            joined = posixpath.normpath(target.lstrip("/"))
        else:
            joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
        if joined in allow_missing:
            continue
        if joined.startswith(".."):
            problems.append("%s -> %s leaves the site folder" % (rel, value))
            continue
        if not (folder / joined).exists():
            problems.append("%s -> %s is missing (%s)" % (rel, value, joined))
    return problems


class AmbiguousProfileSite:
    """A saved site with two server profiles that use its folder."""

    def __init__(self, tmp):
        self.root = tmp / "settings-multi-root"
        self.site = self.root / "multi-site"
        self.site.mkdir(parents=True)
        (self.site / "index.html").write_text("<h1>Multi home</h1>\n", encoding="utf-8")
        (self.site / "other.html").write_text("<h1>Multi other</h1>\n", encoding="utf-8")
        (self.site / "third.html").write_text("<h1>Multi third</h1>\n", encoding="utf-8")
        (self.site / ".sitegrab").write_text(json.dumps({
            "url": "https://multi.example/", "start": "index.html", "paths": {},
        }), encoding="utf-8")
        self.app = webui_module.App(str(self.root))
        self.manager = servers_module.ServerManager(str(tmp / "settings-multi-profiles"))
        self.first = self.save_profile("Multi index", "index.html")
        self.second = self.save_profile("Multi other", "other.html")
        self.app.servers = self.manager
        self.other = tmp / "settings-multi-other"
        self.other.mkdir()
        (self.other / "index.html").write_text("<h1>Other</h1>\n",
                                               encoding="utf-8")

    def save_profile(self, name, start):
        return self.manager.save({
            "name": name, "template": "files", "mode": "files",
            "folder": str(self.site), "port": "0", "start": start,
            "spa": "no", "read_only": "no", "cookies": "", "target": "",
            "command": "", "file": "",
        })

    def recent(self):
        return next((item for item in self.app.recent().get("sites") or []
                     if item.get("name") == "multi-site"), {})

    def profiles(self):
        return {item.get("file"): (item.get("folder"), item.get("start"))
                for item in self.manager.profiles()}

    def starts(self):
        return {item.get("file"): item.get("start")
                for item in self.manager.profiles()}

    def marker(self):
        return (self.site / ".sitegrab").read_text(encoding="utf-8")

    def write_marker(self, text):
        (self.site / ".sitegrab").write_text(text, encoding="utf-8")

    @staticmethod
    def attempt(action):
        try:
            action()
        except ValueError as exc:
            return str(exc)
        return ""


def main():
    tmp = Path(tempfile.mkdtemp(prefix="sitegrab-selftest-"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = "http://127.0.0.1:%d/" % server.server_address[1]
    for attr in ("seen_user_agents", "seen_accepts",
                 "seen_accept_languages", "seen_referers"):
        setattr(server, attr, set())

    failures = []
    try:
        print("Test site: %s" % url)
        print("\nFile names")
        for name, ok in (
            ("case key ignores letter case",
             paths_module.case_key("A/B.html") == paths_module.case_key("a/b.html")),
            ("hashed name keeps the extension",
             paths_module.with_hash("a.html", "8f3a") == "a_8f3a.html"),
        ):
            if not check(name, ok):
                failures.append(name)
        print("\nFirst crawl (depth 3)")
        result, events = crawl(url, tmp / "run1", 3)
        site = Path(result.site_dir)
        index_text = (site / "index.html").read_text("utf-8") if (site / "index.html").exists() else ""
        style_text = (site / "style.css").read_text("utf-8") if (site / "style.css").exists() else ""
        extra_text = (site / "extra.css").read_text("utf-8") if (site / "extra.css").exists() else ""
        about_text = (site / "about" / "index.html").read_text("utf-8") \
            if (site / "about" / "index.html").exists() else ""
        latin_file = site / "latin.html"
        latin_text = latin_file.read_text("utf-8") if latin_file.exists() else ""
        base_file = site / "jsbase.html"
        base_text = base_file.read_text("utf-8") if base_file.exists() else ""
        abs_file = site / "jsabs.js"
        abs_text = abs_file.read_text("utf-8") if abs_file.exists() else ""
        path_file = site / "jspath.html"
        path_text = path_file.read_text("utf-8") if path_file.exists() else ""
        latin_json = site / "data" / "latin.json"
        latin_bytes = latin_json.read_bytes() if latin_json.exists() else b""
        lazy_file = site / "lazy.html"
        lazy_text = lazy_file.read_text("utf-8") if lazy_file.exists() else ""
        panel_file = site / "panel.html"
        panel_text = panel_file.read_text("utf-8") if panel_file.exists() else ""
        panel_data_file = site / "data-panel.html"
        panel_data_text = (panel_data_file.read_text("utf-8")
                           if panel_data_file.exists() else "")
        case_upper = site / "Case.html"
        case_files = sorted(p for p in site.iterdir()
                            if p.name.startswith("case_") and p.suffix == ".html")
        case_lower = case_files[0] if len(case_files) == 1 else None
        case_upper_text = case_upper.read_text("utf-8") if case_upper.exists() else ""
        case_lower_text = (case_lower.read_text("utf-8") if case_lower else "")
        case_upper_css = site / "Case.css"
        case_css_files = sorted(p for p in site.iterdir()
                                if p.name.startswith("case_") and p.suffix == ".css")
        case_css = case_css_files[0] if len(case_css_files) == 1 else None
        case_css_text = case_css.read_text("utf-8") if case_css else ""
        manifest_file = site / "manifest.json"
        try:
            manifest = json.loads(manifest_file.read_text("utf-8"))
        except (OSError, ValueError):
            manifest = {}
        manifest_entries = manifest.get("entries") if isinstance(manifest, dict) else None
        if not isinstance(manifest_entries, dict):
            manifest_entries = {}
        start_entry = manifest_entries.get(url, {})
        manifest_page_files = [p for p in site.iterdir()
                               if p.name.startswith("manifest_") and p.suffix == ".json"]

        checks = [
            ("start page saved", (site / "index.html").exists()),
            ("start file in result", result.start_file.endswith("index.html")),
            ("page link made local", 'href="about/index.html"' in index_text),
            ("fragment kept", 'href="blog/post.html#top"' in index_text),
            ("offsite link left alone", 'href="https://example.org/offsite"' in index_text),
            ("base tag made local", 'href="."' in index_text),
            ("query page saved", len(list(site.glob("index.q*.html"))) == 1),
            ("srcset rewritten", "img/pic.png 1x" in index_text and "img/big.png 2x" in index_text),
            ("srcset descriptor not fetched",
             all("1.5x" not in message for message in result.error_messages)),
            ("inline style rewritten", "url('img/bg.png')" in index_text),
            ("custom property url made root-relative", 'url("/img/bg.png")' in index_text),
            ("style block rewritten", 'url("img/style.png")' in index_text
             and (site / "img" / "style.png").exists()),
            ("css saved", bool(style_text)),
            ("css import rewritten", '"extra.css"' in style_text),
            ("css url rewritten", '"img/bg.png"' in style_text),
            ("css font rewritten", "fonts/f.ttf" in extra_text),
            ("external custom property url made root-relative",
             'url("/img/pic.png")' in extra_text),
            ("about page saved", bool(about_text)),
            ("about link comes back", 'href="../index.html"' in about_text),
            ("image saved", (site / "img" / "pic.png").exists()),
            ("css image saved", (site / "img" / "bg.png").exists()),
            ("font saved", (site / "fonts" / "f.ttf").exists()),
            ("pdf saved", (site / "download.pdf").exists()),
            ("redirect copy saved", (site / "redir.html").exists()),
            ("redirect target saved from a later level", (site / "target.html").exists()),
            ("same-path pages saved", (site / "same.html").exists()),
            ("same-path pages kept apart",
             (site / "same.html").exists()
             and len([p for p in site.iterdir()
                      if p.name.startswith("same_") and p.suffix == ".html"]) == 1),
            ("case-different pages both saved",
             case_upper.exists() and case_lower is not None),
            ("case collision gets a short hash",
             case_lower is not None
             and re.fullmatch(r"case_[0-9a-f]{8}\.html", case_lower.name) is not None,
             case_lower.name if case_lower else "missing"),
            ("case pages keep their own text",
             "Upper case page" in case_upper_text
             and "Lower case page" in case_lower_text),
            ("case link points to the hashed file",
             case_lower is not None and ('href="%s"' % case_lower.name) in index_text,
             index_text[:300]),
            ("case-different styles both saved",
             case_upper_css.exists() and case_css is not None),
            ("case style link is hashed",
             case_css is not None and ('href="%s"' % case_css.name) in index_text
             and "color: blue" in case_css_text, index_text[:300]),
            ("manifest lists the start page",
             start_entry.get("status") == "complete"
             and start_entry.get("local_path") == "index.html", str(start_entry)),
            ("manifest keeps an ETag", bool(start_entry.get("etag"))),
            ("manifest keeps Last-Modified", bool(start_entry.get("last_modified"))),
            ("site page named manifest.json is kept",
             len(manifest_page_files) == 1
             and "Manifest page" in manifest_page_files[0].read_text("utf-8")),
            ("file collision is explained",
             any("saved as" in str(event.get("message", ""))
                 for event in events if event.get("type") == "log")),
            ("latin text kept", "Café" in latin_text),
            ("charset made utf-8", 'charset="utf-8"' in latin_text.lower()),
            ("robots.txt kept out secret", not (site / "secret").exists()),
            ("robots skip counted", result.robots_skipped >= 1, str(result.robots_skipped)),
            ("404 counted", result.errors >= 1, str(result.errors)),
            ("several pages saved", result.pages >= 4, str(result.pages)),
            ("files saved", result.files >= 8, str(result.files)),
        ]
        for item in checks:
            name, ok = item[0], item[1]
            detail = item[2] if len(item) > 2 else ""
            if not check(name, ok, detail):
                failures.append(name)

        if not check("end report gives the skipped count and reason",
                     result.skip_reasons.get("blocked by robots.txt", 0) >= 1
                     and result.to_dict().get("skipped_total")
                     == sum(result.skip_reasons.values())
                     and result.to_dict().get("skip_report")
                     == engine_module.skip_report(result.skip_reasons)
                     and engine_module.skip_report(result.skip_reasons)
                     .startswith("Skipped ")
                     and "blocked by robots.txt" in engine_module.skip_report(
                         result.skip_reasons),
                     repr(result.skip_reasons)):
            failures.append("end report first crawl")

        if not check("skipped links are named with their reasons",
                     any("secret/page.html" in item
                         and "blocked by robots.txt" in item
                         for item in result.to_dict().get("skipped_messages") or []),
                     repr(result.to_dict().get("skipped_messages"))[:240]):
            failures.append("skipped link names")
        if not check("failed files are named in the result",
                     any("missing.html" in item
                         for item in result.to_dict().get("error_messages") or []),
                     repr(result.error_messages[:3])):
            failures.append("failed file names")
        if not check("download result reports basic mode on a normal crawl",
                     result.to_dict().get("render_mode") == "basic"
                     and result.to_dict().get("render_mode_label") == "Basic mode",
                     repr(result.to_dict().get("render_mode"))):
            failures.append("render mode basic")

        stock_result, _stock_events = crawl(url + "completion.html",
                                            tmp / "run-completion", 0,
                                            robots=False, sitemap=False)
        stock_dict = stock_result.to_dict()
        stock_hints = (stock_dict.get("live_check") or {}).get("live_requests") or []
        stock_site = Path(stock_result.site_dir)
        if not check("download report names a live request even with zero errors",
                     stock_result.errors == 0
                     and (stock_site / "completion.html").is_file()
                     and (stock_site / "completion.css").is_file()
                     and (stock_dict.get("live_check") or {}).get("hint")
                     == servers_module.CHECK_HINT
                     and (stock_dict.get("live_check") or {}).get("needs_live") is True
                     and "asks another host" in ((stock_dict.get("live_check") or {})
                                                  .get("reason") or "")
                     and any("quotes.example/api/stock" in item
                             and "another host" in item for item in stock_hints),
                     repr(stock_hints)[:300]):
            failures.append("completion live hint")

        problems = link_problems(site, allow_missing={"missing.html", "deep.html"})
        if not check("all saved links point at saved files", not problems,
                     "; ".join(problems[:4])):
            failures.append("link check")

        js_assets = [
            ("import-map module saved", (site / "js" / "lib.js").exists()),
            ("nested module import saved", (site / "js" / "helper.js").exists()),
            ("script fetch data saved", bool(list((site / "data").glob("info.q*.json")))),
            ("script comments are not downloaded", not (site / "img" / "comment.png").exists()),
            ("inline script base made local", "window.assetBase = '/static/'" in base_text),
            ("script base asset saved", (site / "static" / "models" / "tiny.glb").exists()),
            ("external script url made local", '"/data/abs.json"' in abs_text
             and "http://" not in abs_text),
            ("external script data saved", (site / "data" / "abs.json").exists()),
            ("script page link made local", 'var aboutPage = "/about/index.html"' in abs_text,
             abs_text[:200]),
            ("script page link keeps its file", '"/blog/post.html"' in abs_text, abs_text[:200]),
            ("inline script page link made local",
             bool(path_text)
             and "about: 'about/index.html'" in path_text
             and "alt: 'about/index.html'" in path_text
             and "post: 'blog/post.html'" in path_text,
             path_text[-300:]),
            ("inline script keeps the site address",
             "home: '%s'" % url in path_text, path_text[-300:]),
            ("latin json saved", bool(latin_bytes)),
            ("latin json not damaged", "caf\xe9".encode("iso-8859-1") in latin_bytes
             and b"\xef\xbf\xbd" not in latin_bytes, repr(latin_bytes[:80])),
            ("lazy page saved", bool(lazy_text)),
            ("lazy video saved", (site / "media" / "clip.mp4").exists()),
            ("lazy poster saved", (site / "media" / "poster.png").exists()),
            ("lazy poster made local", 'data-poster="media/poster.png"' in lazy_text,
             lazy_text[:400]),
            ("lazy frame page saved", (site / "frame.html").exists()),
            ("lazy frame made local", 'data-src="frame.html"' in lazy_text, lazy_text[:400]),
            ("lazy background made local", 'data-bg="img/bg.png"' in lazy_text,
             lazy_text[:400]),
            ("lazy setting left alone", 'data-lazy="true"' in lazy_text),
            ("script page downloaded", (site / "data-panel.html").exists()),
            ("script page made local", "info: 'data-panel.html'" in panel_text,
             panel_text[-300:]),
            ("script page links are not followed", not (site / "deep.html").exists()),
            ("script page image saved", (site / "panel.png").exists()),
            ("script page image made local", 'src="panel.png"' in panel_data_text,
             panel_data_text[:300]),
            ("script action page is not fetched", not (site / "logout.html").exists()),
            ("lazy site root left alone", 'data-bg="/"' in lazy_text
             and 'data-bg="index.html"' not in lazy_text, lazy_text[:400]),
        ]
        for item in js_assets:
            name, ok = item[0], item[1]
            detail = item[2] if len(item) > 2 else ""
            if not check(name, ok, detail):
                failures.append(name)

        print("\nRequest headers")
        agents = getattr(server, "seen_user_agents", set())
        if not check("default user agent is a desktop browser",
                     any("Mozilla/5.0 (Macintosh" in a and "Chrome/" in a
                         for a in agents), ", ".join(sorted(agents))[:160]):
            failures.append("browser user agent")
        accepts = getattr(server, "seen_accepts", set())
        if not check("browser Accept header is sent",
                     any("text/html" in a and "image/avif" in a for a in accepts),
                     ", ".join(sorted(accepts))[:160]):
            failures.append("browser accept")
        languages = getattr(server, "seen_accept_languages", set())
        if not check("Accept-Language is sent",
                     any("en-US" in a for a in languages),
                     ", ".join(sorted(languages))[:160]):
            failures.append("browser language")
        referers = getattr(server, "seen_referers", set())
        if not check("linked files get a Referer",
                     any(r.startswith(url) for r in referers if r),
                     ", ".join(sorted(r for r in referers if r))[:160]):
            failures.append("browser referer")
        if not check("a deeper page supplies the Referer for its files",
                     any(r == url + "lazy.html" for r in referers if r),
                     ", ".join(sorted(r for r in referers if r))[:160]):
            failures.append("page referer")
        if not check("a script page gets its page Referer",
                     any(r == url + "panel.html" for r in referers if r),
                     ", ".join(sorted(r for r in referers if r))[:160]):
            failures.append("script page referer")
        if not check("CSS gets a CSS Accept",
                     any("text/css" in a for a in accepts),
                     ", ".join(sorted(accepts))[:160]):
            failures.append("css accept")
        if not check("images get an image Accept",
                     any(a.startswith("image/") for a in accepts),
                     ", ".join(sorted(accepts))[:160]):
            failures.append("image accept")
        from sitegrab.engine import _same_origin
        if not check("different ports use origin-only Referer",
                     not _same_origin("http://127.0.0.1:8000/a",
                                      "http://127.0.0.1:8001/b")):
            failures.append("referer port")
        if not check("www hosts are cross-origin",
                     not _same_origin("https://www.example.com/",
                                      "https://example.com/")):
            failures.append("referer www")
        if not check("same origins match",
                     _same_origin("https://example.com/a",
                                  "https://example.com/b")):
            failures.append("referer same origin")

        server.seen_user_agents.clear()
        crawl(url + "plain.html", tmp / "run-agent", 0,
              robots=False, user_agent="SiteGrab-Test/9")
        if not check("custom User-Agent is sent",
                     "SiteGrab-Test/9" in server.seen_user_agents,
                     ", ".join(sorted(server.seen_user_agents))[:160]):
            failures.append("custom user agent")

        result_blocked, _ = crawl(url + "secret/page.html",
                                  tmp / "run-robots-blocked", 0)
        site_blocked = Path(result_blocked.site_dir)
        result_allowed, _ = crawl(url + "secret/page.html",
                                  tmp / "run-robots-allowed", 0, robots=False)
        site_allowed = Path(result_allowed.site_dir)
        if not check("robots.txt blocks a direct page",
                     not (site_blocked / "secret" / "page.html").exists()):
            failures.append("robots direct block")
        if not check("ignoring robots saves the page",
                     (site_allowed / "secret" / "page.html").exists()):
            failures.append("robots direct allow")

        print("\nStatic parser")
        result_parser, _ = crawl(url + "parser.html", tmp / "run-parser", 1,
                                 sitemap=False)
        parser_site = Path(result_parser.site_dir)
        parser_css_file = parser_site / "parser.css"
        parser_css_text = (parser_css_file.read_text(encoding="utf-8")
                           if parser_css_file.exists() else "")
        parser_checks = [
            ("link in a comment is not fetched",
             not (parser_site / "comment-only.png").exists()),
            ("name in a regex or hidden string is not fetched",
             not (parser_site / ".logo.js").exists()),
            ("plain CSS string is not fetched",
             not (parser_site / "logo.js").exists()),
            ("folder and bare script strings are not fetched",
             not any((parser_site / part).exists()
                     for part in ("api", "some", "models", "assets", "static"))),
            ("dynamic template is not guessed",
             not any(parser_site.glob("parser-*.png"))),
            ("CSS custom image after a semicolon is saved",
             (parser_site / "img" / "custom.png").exists()),
            ("CSS custom image uses a site-root path",
             'url("/img/custom.png")' in parser_css_text, parser_css_text[-200:]),
            ("CSS image-set image is saved",
             (parser_site / "img" / "set.png").exists()),
            ("CSS escape in an address is decoded",
             (parser_site / "img" / "escape.png").exists()),
            ("CSS src font is saved",
             (parser_site / "fonts" / "p.woff2").exists()),
            ("string asset is saved",
             (parser_site / "parser-module.js").exists()),
            ("static template asset is saved",
             any(parser_site.glob("parser-data.q*.json"))),
            ("dynamic import is saved",
             (parser_site / "parser-import.js").exists()),
            ("module import is saved",
             (parser_site / "parser-static.js").exists()),
            ("CSS import is saved", (parser_site / "extra.css").exists()),
            ("CSS image is saved", (parser_site / "img" / "pic.png").exists()),
            ("no false link errors", result_parser.errors == 0,
             "; ".join(result_parser.error_messages[:3])),
        ]
        for item in parser_checks:
            name, ok = item[0], item[1]
            detail = item[2] if len(item) > 2 else ""
            if not check(name, ok, detail):
                failures.append(name)

        print("\nDeep asset chain")
        result_deep, _ = crawl(url + "deepcss.html", tmp / "run-deep", 0,
                               sitemap=False)
        deep_site = Path(result_deep.site_dir)
        deep_checks = [
            ("deep CSS 10 is saved", (deep_site / "deepcss" / "10.css").exists()),
            ("deep CSS 11 is saved", (deep_site / "deepcss" / "11.css").exists()),
            ("deep CSS 12 is saved", (deep_site / "deepcss" / "12.css").exists()),
            ("deep CSS image is saved",
             (deep_site / "deepcss" / "pic.png").exists()),
            ("deep chain has no errors", result_deep.errors == 0,
             "; ".join(result_deep.error_messages[:3])),
        ]
        for item in deep_checks:
            name, ok = item[0], item[1]
            detail = item[2] if len(item) > 2 else ""
            if not check(name, ok, detail):
                failures.append(name)

        print("\nSitemap")
        import sitegrab.sitemaps as sitemap_module
        parser_checks = [
            ("sitemap parser reads a BOM",
             sitemap_module.entries(SITEMAP_BOM.decode("utf-8"))
             == ("urlset", ["/from-bom-sitemap.html"])),
            ("sitemap parser rejects broken XML",
             sitemap_module.entries(SITEMAP_BAD.decode("utf-8")) == ("bad", [])),
            ("sitemap parser skips image locs",
             sitemap_module.entries(
                 '<urlset><url><loc>https://a.test/x</loc>'
                 '<image:image xmlns:image="http://x/image">'
                 '<image:loc>https://a.test/p.png</image:loc>'
                 '</image:image></url></urlset>')
             == ("urlset", ["https://a.test/x"])),
        ]
        for name, ok in parser_checks:
            if not check(name, ok):
                failures.append(name)
        sitemap_checks = [
            ("sitemap page is saved", (site / "unlinked.html").exists()),
            ("child sitemap is read", (site / "sitemap-extra.html").exists()),
            ("/sitemap.xml is read too", (site / "from-default-sitemap.html").exists()),
            ("gzip sitemap is read", (site / "from-gzip-sitemap.html").exists()),
            ("BOM sitemap is read", (site / "from-bom-sitemap.html").exists()),
            ("binary sitemap page is saved", (site / "only-sitemap.pdf").exists()),
            ("links of a sitemap page are followed",
             (site / "sitemap-child.html").exists()),
            ("robots.txt still blocks a sitemap page",
             not (site / "secret" / "page.html").exists()),
            ("off-site sitemap pages are skipped",
             not any("offsite-sitemap" in path.as_posix()
                     for path in site.rglob("*"))),
            ("sitemap pages are reported",
             any("Sitemap added" in str(event.get("message", ""))
                 for event in events if event.get("type") == "log")),
        ]
        for name, ok in sitemap_checks:
            if not check(name, ok):
                failures.append(name)

        print("\nPick pages")
        discover_events = []
        discover_crawler = Crawler(
            url,
            Options(out_root=str(tmp / "discover-out"), depth=1, max_pages=100,
                    robots=True, sitemap=True, timeout=10, threads=4),
            on_event=discover_events.append,
        )
        discover_result = discover_crawler.discover_pages()
        discover_entries = {item["url"]: item
                            for item in discover_result.get("pages") or []}
        discover_urls = set(discover_entries)
        pick_checks = [
            ("page picker shows the start page first",
             bool(discover_result["pages"])
             and discover_result["pages"][0]["url"] == url,
             repr((discover_result.get("pages") or [])[:2])),
            ("page picker finds pages from links",
             url + "about/" in discover_urls
             and url + "blog/post.html" in discover_urls),
            ("page picker finds pages from sitemaps",
             url + "unlinked.html" in discover_urls
             and url + "from-gzip-sitemap.html" in discover_urls
             and url + "from-default-sitemap.html" in discover_urls),
            ("page picker follows links from sitemap pages",
             url + "sitemap-child.html" in discover_urls),
            ("page picker leaves out binary sitemap files",
             url + "only-sitemap.pdf" not in discover_urls
             and url + "download.pdf" not in discover_urls),
            ("page picker skips robots-blocked pages",
             url + "secret/page.html" not in discover_urls),
            ("page picker groups pages by section",
             discover_entries.get(url + "about/", {}).get("section") == "/about/"
             and discover_entries.get(url + "blog/post.html", {}).get("section") == "/blog/"
             and discover_entries.get(url, {}).get("section") == "/"),
            ("page picker does not save files",
             not (tmp / "discover-out").exists()),
            ("page picker logs the page count",
             any("Found" in str(event.get("message", ""))
                 and "links and sitemaps" in str(event.get("message", ""))
                 for event in discover_events if event.get("type") == "log")),
        ]
        for name, ok, *detail in pick_checks:
            if not check(name, ok, detail[0] if detail else ""):
                failures.append(name)
        discover_zero = Crawler(
            url,
            Options(out_root=str(tmp / "discover-zero"), depth=0,
                    max_pages=100, robots=True, sitemap=True, timeout=10),
        ).discover_pages()
        if not check("page picker at depth 0 shows only the start page",
                     [item["url"] for item in discover_zero["pages"]] == [url],
                     repr([item["url"] for item in discover_zero["pages"]][:4])):
            failures.append("pick depth zero")
        discover_include = Crawler(
            url,
            Options(out_root=str(tmp / "discover-include"), depth=1,
                    max_pages=100, robots=True, sitemap=True, timeout=10,
                    include=("/blog/",)),
        ).discover_pages()
        include_urls = {item["url"] for item in discover_include["pages"]}
        if not check("page picker uses the include filter",
                     url in include_urls
                     and url + "blog/post.html" in include_urls
                     and url + "about/" not in include_urls,
                     repr(sorted(include_urls))[:200]):
            failures.append("pick include filter")
        old_discover_fetch = engine_module.DISCOVER_MAX_FETCH
        engine_module.DISCOVER_MAX_FETCH = 1
        try:
            discover_limited = Crawler(
                url,
                Options(out_root=str(tmp / "discover-limited"), depth=2,
                        max_pages=100, robots=True, sitemap=True, timeout=10,
                        threads=2),
            ).discover_pages()
        finally:
            engine_module.DISCOVER_MAX_FETCH = old_discover_fetch
        if not check("page picker says when it stopped checking links early",
                     discover_limited.get("limited") is True
                     and "Checked 1 pages for links"
                     in (discover_limited.get("note") or ""),
                     repr(discover_limited.get("note"))):
            failures.append("pick fetch limit")
        pick_site_key = paths_module.site_key(url)
        pick_run = Crawler(
            url,
            Options(out_root=str(tmp / "pick-run"), depth=1, max_pages=100,
                    robots=True, sitemap=True, threads=4, timeout=10,
                    pick_pages=(url + "about/",)),
        ).run()
        pick_site = tmp / "pick-run" / pick_site_key
        pick_about = pick_site / "about" / "index.html"
        pick_about_text = (pick_about.read_text("utf-8")
                           if pick_about.exists() else "")
        pick_marker_path = pick_site / ".sitegrab"
        try:
            pick_marker = json.loads(pick_marker_path.read_text("utf-8"))
        except (OSError, ValueError):
            pick_marker = {}
        pick_run_checks = [
            ("picked page download saves the picked page",
             pick_about.exists() and pick_run.pages == 1,
             "pages=%d" % pick_run.pages),
            ("picked page download opens the first picked page",
             pick_run.start_file.replace("\\", "/").endswith("about/index.html")
             and Path(pick_run.start_file).exists(),
             pick_run.start_file),
            ("picked page download records the open page",
             str(pick_marker.get("start") or "").replace("\\", "/")
             .endswith("about/index.html"),
             repr(pick_marker.get("start"))),
            ("picked page download saves the files that page uses",
             (pick_site / "img" / "pic.png").exists()),
            ("picked page download leaves out unselected pages",
             not (pick_site / "index.html").exists()
             and not (pick_site / "blog" / "post.html").exists()
             and not (pick_site / "lazy.html").exists()
             and not (pick_site / "unlinked.html").exists()),
            ("picked page keeps a link to an unpicked page online",
             url + "blog/post.html" in pick_about_text,
             pick_about_text[:160]),
            ("picked page download has no errors",
             pick_run.errors == 0, "; ".join(pick_run.error_messages[:2])),
        ]
        for name, ok, *detail in pick_run_checks:
            if not check(name, ok, detail[0] if detail else ""):
                failures.append(name)

        print("\nLocal viewer")
        viewer, viewer_port = start_viewer(str(site))
        base = "http://127.0.0.1:%d" % viewer_port

        def get_viewer(path):
            try:
                with urllib.request.urlopen(base + path, timeout=10) as response:
                    return response.status, response.headers.get("Content-Type", ""), response.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.headers.get("Content-Type", ""), exc.read()

        try:
            status, mime, body = get_viewer("/about")
            if not check("viewer finds a folder page", status == 200 and b"About" in body,
                         "%s %s" % (status, mime)):
                failures.append("viewer page")
            status, mime, body = get_viewer("/js/lib.js")
            if not check("viewer sends JavaScript type", status == 200 and "javascript" in mime,
                         "%s %s" % (status, mime)):
                failures.append("viewer js mime")
            status, mime, body = get_viewer("/data/info.json?v=2")
            if not check("viewer finds a query fetch", status == 200 and b"answer" in body,
                         "%s %s" % (status, mime)):
                failures.append("viewer query")
            status, _, _ = get_viewer("/not-saved.json")
            if not check("viewer returns 404 for missing files", status == 404, str(status)):
                failures.append("viewer 404")
            connection = http.client.HTTPConnection("127.0.0.1", viewer_port, timeout=10)
            connection.request("GET", "/", headers={"Host": "attacker.example"})
            bad_response = connection.getresponse()
            bad_host = bad_response.status
            bad_response.read()
            connection.close()
            if not check("viewer rejects a foreign Host", bad_host == 403, str(bad_host)):
                failures.append("viewer host")
            outside = tmp / "outside-viewer"
            outside.mkdir()
            (outside / "index.html").write_text("Outside index", encoding="utf-8")
            (outside / "secret.html").write_text("Outside secret", encoding="utf-8")
            links_ready = True
            try:
                (site / "escape.html").symlink_to(outside / "secret.html")
                (site / "escape-dir").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                links_ready = False
            if not links_ready:
                print("  skip: symbolic links are not allowed here.")
            else:
                status, _, _ = get_viewer("/escape.html")
                if not check("viewer blocks a file symlink outside the site",
                             status == 404, str(status)):
                    failures.append("viewer symlink file")
                status, _, _ = get_viewer("/escape-dir/index.html")
                if not check("viewer blocks a folder symlink outside the site",
                             status == 404, str(status)):
                    failures.append("viewer symlink folder")
        finally:
            stop_viewer(viewer)

        print("\nLive relay")
        relay_site = tmp / "relay-site"
        relay_site.mkdir()
        (relay_site / "index.html").write_text(
            "<!doctype html><h1>Relay home</h1>\n", encoding="utf-8")
        (relay_site / ".sitegrab").write_text(json.dumps({
            "url": url,
            "start": "index.html",
            "paths": {url + "relay-data.json?v=2": "relay-data.qtest.json"},
        }), encoding="utf-8")

        def relay_get(port, path, headers=None):
            request = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                                             headers=headers or {})
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return (response.status, dict(response.headers), response.read())
            except urllib.error.HTTPError as exc:
                return exc.code, dict(exc.headers), exc.read()

        off_viewer, off_port = start_viewer(str(relay_site))
        try:
            status, _, _ = relay_get(off_port, "/relay-only.js")
            if not check("relay is off by default", status == 404, str(status)):
                failures.append("relay off")
        finally:
            stop_viewer(off_viewer)

        relay_viewer, relay_port = start_viewer(str(relay_site), relay=True)
        try:
            status, headers, body = relay_get(relay_port, "/relay-only.js")
            if not check("relay fetches a missing file from the live site",
                         status == 200 and b"sitegrabRelay" in body
                         and headers.get("X-SiteGrab-Relay") == "live",
                         "%s %r" % (status, headers)):
                failures.append("relay fetch")
            if not check("relay keeps the reply in the saved folder",
                         (relay_site / "relay-only.js").exists()):
                failures.append("relay cache")
            status, headers, body = relay_get(relay_port, "/relay-only.js")
            if not check("relay uses the kept reply after the first open",
                         status == 200 and b"sitegrabRelay" in body
                         and "X-SiteGrab-Relay" not in headers,
                         "%s %r" % (status, headers)):
                failures.append("relay cache read")
            status, _, body = relay_get(relay_port, "/relay-data.json?v=2")
            if not check("relay passes a query to the live site",
                         status == 200 and b"live" in body, str(status)):
                failures.append("relay query")
            status, _, body = relay_get(relay_port, "/relay-data.qtest.json")
            if not check("relay maps a saved name back to its live address",
                         status == 200 and b"live" in body
                         and (relay_site / "relay-data.qtest.json").exists(),
                         str(status)):
                failures.append("relay reverse map")
            status, _, body = relay_get(relay_port, "/relay-alias.js")
            if not check("relay keeps a JavaScript reply with another type name",
                         status == 200 and (relay_site / "relay-alias.js").exists(),
                         str(status)):
                failures.append("relay mime alias")
            status, headers, body = relay_get(
                relay_port, "/relay-sw.js", {"Service-Worker": "script"})
            if not check("relay passes service-worker headers",
                         status == 200 and headers.get("Service-Worker-Allowed") == "/"
                         and getattr(server, "last_service_worker", "") == "script",
                         "%s %r" % (status, headers)):
                failures.append("relay service worker")
            status, _, _ = relay_get(relay_port, "/relay-data.json?v=4",
                                     {"Referer": "http://127.0.0.1:1/x"})
            if not check("relay refuses a page from another local port",
                         status == 403, str(status)):
                failures.append("relay local port")
            if not check("relay uses the same browser user agent as the crawler",
                         serve_module.RELAY_AGENT == engine_module.DEFAULT_AGENT):
                failures.append("relay user agent")
            relay_args = cli_module.build_serve_parser().parse_args(["x", "--relay"])
            if not check("serve command has a relay switch", relay_args.relay):
                failures.append("relay cli")
            status, _, _ = relay_get(relay_port, "/relay-missing.json")
            if not check("relay reports a missing live file as 404",
                         status == 404, str(status)):
                failures.append("relay missing")
            status, _, _ = relay_get(relay_port, "/relay-data.json?v=3",
                                     {"Sec-Fetch-Site": "cross-site"})
            if not check("relay refuses a cross-site request",
                         status == 403, str(status)):
                failures.append("relay cross-site")
            request = urllib.request.Request(
                "http://127.0.0.1:%d/relay-only.js" % relay_port,
                data=b"change", method="POST")
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    post_status = response.status
            except urllib.error.HTTPError as exc:
                post_status = exc.code
            if not check("relay does not send a POST to the live site",
                         post_status == 404, str(post_status)):
                failures.append("relay post")
        finally:
            stop_viewer(relay_viewer)

        no_marker = tmp / "no-marker"
        no_marker.mkdir()
        (no_marker / "index.html").write_text("<h1>No marker</h1>", encoding="utf-8")
        relay_refused = False
        try:
            start_viewer(str(no_marker), relay=True)
        except ValueError:
            relay_refused = True
        if not check("relay asks for a saved site address", relay_refused):
            failures.append("relay no marker")

        print("\nWeb interface safety")
        failures.extend(webui_checks.run(tmp, check))

        print("\nLocal exercise runner")
        exercise_result, _ = crawl(url + "monkey.html", tmp / "run-exercise", 0,
                                   interactive_mode=True)
        exercise_site = Path(exercise_result.site_dir)
        exercise_page = exercise_site / "monkey.html"
        exercise_text = (exercise_page.read_text("utf-8")
                         if exercise_page.exists() else "")
        exercise_sidecar = exercise_site / "monkey.html.sitegrab-tests.json"
        exercise_data = {}
        if exercise_sidecar.exists():
            try:
                exercise_data = json.loads(exercise_sidecar.read_text("utf-8"))
            except ValueError:
                exercise_data = {}
        if not check("exercise page and tests are saved",
                     exercise_page.exists() and len(exercise_data.get("tests", [])) == 3,
                     str(exercise_data.get("tests", []))[:250]):
            failures.append("exercise sidecar")
        if not check("exercise form points to the local runner",
                     "/_sitegrab/run?page=monkey.html" in exercise_text
                     and "sitegrab_token=__SITEGRAB_TOKEN__" in exercise_text
                     and "<form name=codeform" in exercise_text,
                     exercise_text[:400]):
            failures.append("exercise form")
        exercise_js_path = exercise_site / "challenge.js"
        exercise_js = (exercise_js_path.read_text("utf-8")
                       if exercise_js_path.exists() else "")
        if not check("shared AJAX script points to the local runner",
                     "/_sitegrab/run?sitegrab_token=__SITEGRAB_TOKEN__" in exercise_js,
                     exercise_js[:400]):
            failures.append("exercise external script")
        if not check("live editor markup is read",
                     "public boolean monkeyTrouble" in exercise_data.get("default_code", "")
                     and exercise_data.get("form_name") == "codeform"):
            failures.append("exercise editor markup")
        script_variants = rewrite.rewrite_external_script(
            "fetch(`/run`); open('POST', '/runx'); send('run');",
            "/run", url + "monkey.html")
        if not check("shared script handles /run, /runx and templates",
                     script_variants.count(
                         "/_sitegrab/run?sitegrab_token=__SITEGRAB_TOKEN__") == 3,
                     script_variants[:400]):
            failures.append("exercise script variants")
        get_form = ('<form name="codeform" method="get">'
                    '<input type=hidden name=id value="p1"></form>')
        if not check("GET exercise form is not changed",
                     rewrite.rewrite_interactive(
                         get_form, url + "monkey.html", "monkey.html", "/run")
                     == get_form):
            failures.append("exercise GET form")
        ace_html = (
            "<html><head><title>ACE</title></head><body>"
            "twice(2) &rarr; 4<br>"
            "<form name=codeform><div id='ace_div'>"
            "<div class='ace_line'>public int twice(int n) {</div>"
            "<div class='ace_line'>  return n * 2;</div>"
            "<div class='ace_line'>}</div>"
            "</div><input type=hidden name=id value='p124'></form>"
            "</body></html>")
        ace_data = interactive.extract_page(ace_html, url + "ace.html", "ace.html")
        ace_code = (ace_data or {}).get("default_code", "")
        if not check("rendered ACE lines keep their breaks",
                     "public int twice(int n) {\n  return n * 2;\n}" in ace_code,
                     repr(ace_code)[:300]):
            failures.append("exercise ACE lines")
        setvalue_html = (
            "<html><head><title>ACE</title></head><body>"
            "twice(3) &rarr; 6<br>"
            "<form name=codeform><div id='ace_div'></div>"
            "<input type=hidden name=id value='p125'></form>"
            "<script>var e = ace.edit('ace_div');"
            "e.setValue(\"public int twice(int n) {\\n  return n * 2;\\n}\");"
            "</script></body></html>")
        setvalue_data = interactive.extract_page(
            setvalue_html, url + "ace.html", "ace.html")
        setvalue_code = (setvalue_data or {}).get("default_code", "")
        if not check("starter code is read from editor.setValue",
                     "return n * 2;" in setvalue_code, repr(setvalue_code)[:300]):
            failures.append("exercise setValue")
        ajax_text = rewrite.rewrite_interactive(
            '<script>fetch("/run", {method: "POST"});</script>',
            url + "monkey.html", "monkey.html", "/run")
        if not check("exercise AJAX call points to the local runner",
                     "/_sitegrab/run?page=monkey.html" in ajax_text):
            failures.append("exercise ajax")
        if java_runner.find_tools() is None:
            print("  skip: Java or the OS sandbox is not available.")
        else:
            exercise_viewer, exercise_port = start_viewer(str(exercise_site))
            exercise_base = "http://127.0.0.1:%d" % exercise_port
            try:
                with urllib.request.urlopen(exercise_base + "/monkey.html",
                                            timeout=10) as response:
                    served_exercise = response.read().decode("utf-8", "replace")
                action_match = re.search(r'action="([^"]+)"', served_exercise)
                action = html.unescape(action_match.group(1)) if action_match else ""
                if not check("served exercise has a local token",
                             action.startswith("/_sitegrab/run?")
                             and "sitegrab_token=" in action
                             and "__SITEGRAB_TOKEN__" not in action,
                             action[:250]):
                    failures.append("exercise token")
                form_url = exercise_base + action
                form_query = parse_qs(urlsplit(action).query)
                with urllib.request.urlopen(exercise_base + "/challenge.js",
                                            timeout=10) as response:
                    served_js = response.read().decode("utf-8", "replace")
                if not check("served AJAX script has a local token",
                             "/_sitegrab/run?sitegrab_token=" in served_js
                             and "__SITEGRAB_TOKEN__" not in served_js):
                    failures.append("exercise JS token")

                def post_exercise(code, url_override=None, origin=None):
                    body = urlencode({
                        "id": "p123", "cuname": "tester", "code": code,
                    }).encode("utf-8")
                    headers = {"Content-Type": "application/x-www-form-urlencoded"}
                    if origin:
                        headers["Origin"] = origin
                    request = urllib.request.Request(
                        url_override or form_url, data=body, headers=headers)
                    try:
                        with urllib.request.urlopen(request, timeout=30) as response:
                            return response.status, response.read().decode("utf-8", "replace")
                    except urllib.error.HTTPError as exc:
                        return exc.code, exc.read().decode("utf-8", "replace")

                correct = (
                    "public boolean monkeyTrouble(boolean aSmile, boolean bSmile) {\n"
                    "  return aSmile == bSmile;\n"
                    "}\n")
                wrong = (
                    "public boolean monkeyTrouble(boolean aSmile, boolean bSmile) {\n"
                    "  return true;\n"
                    "}\n")
                broken = (
                    "public boolean monkeyTrouble(boolean aSmile, boolean bSmile) {\n"
                    "  return ;\n"
                    "}\n")
                status, good_html = post_exercise(correct)
                if not check("correct exercise code passes",
                             status == 200 and "3 of 3 tests passed" in good_html
                             and ">OK<" in good_html,
                             good_html[:300]):
                    failures.append("exercise pass")
                status, bad_html = post_exercise(wrong)
                if not check("wrong exercise code fails a case",
                             status == 200 and "2 of 3 tests passed" in bad_html
                             and ">X<" in bad_html,
                             bad_html[:300]):
                    failures.append("exercise fail")
                status, compile_html = post_exercise(broken)
                if not check("bad exercise code shows a compile error",
                             status == 200 and "Compilation failed" in compile_html
                             and "sitegrab-error" in compile_html
                             and "line:" in compile_html
                             and 'data-line="' in compile_html,
                             compile_html[:300]):
                    failures.append("exercise compile error")
                spoof = (
                    "public boolean monkeyTrouble(boolean aSmile, boolean bSmile) {\n"
                    "  System.out.println(\"SITEGRAB|0|OK|spoofed\");\n"
                    "  System.exit(0);\n"
                    "  return false;\n"
                    "}\n")
                status, spoof_html = post_exercise(spoof)
                if not check("submitted output cannot forge a pass",
                             status == 200 and "3 of 3 tests passed" not in spoof_html
                             and "exited early" in spoof_html,
                             spoof_html[:300]):
                    failures.append("exercise spoof")
                exit_early = (
                    "public boolean monkeyTrouble(boolean aSmile, boolean bSmile) {\n"
                    "  if (aSmile && !bSmile) { System.exit(0); }\n"
                    "  return aSmile == bSmile;\n"
                    "}\n")
                status, exit_html = post_exercise(exit_early)
                if not check("a clean System.exit fails the run",
                             status == 200 and "exited early" in exit_html
                             and "3 of 3 tests passed" not in exit_html,
                             exit_html[:300]):
                    failures.append("exercise early exit")
                ctor_spec = dict(exercise_data)
                ctor_spec["tests"] = ctor_spec.get("tests") or []
                ctor_code = (
                    "public Solution() { throw new RuntimeException(\"no\"); }\n"
                    "public boolean monkeyTrouble(boolean a, boolean b) "
                    "{ return a == b; }\n")
                ctor_result = java_runner.run_tests(ctor_spec, ctor_code)
                if not check("a broken constructor is reported as such",
                             ctor_result.get("status") == "failed"
                             and "Cannot create the class"
                             in ctor_result.get("message", "")
                             and "exited early" not in ctor_result.get("message", ""),
                             str(ctor_result)[:300]):
                    failures.append("exercise constructor")
                hidden_spec = {
                    "class_name": "Solution", "method": "probe", "static": True,
                    "return_type": "boolean", "parameters": [],
                    "tests": [{"input": [], "expected": "true"}],
                }
                hidden_code = (
                    "public static boolean probe() {\n"
                    "  try {\n"
                    "    return !java.nio.file.Files.exists("
                    "java.nio.file.Paths.get(\"Runner.java\"))\n"
                    "        && !java.nio.file.Files.exists("
                    "java.nio.file.Paths.get(\"Runner.class\"));\n"
                    "  } catch (Throwable t) { return false; }\n"
                    "}\n")
                hidden_result = java_runner.run_tests(hidden_spec, hidden_code)
                if not check("the runner hides its source and class",
                             hidden_result.get("status") == "ok",
                             str(hidden_result)[:300]):
                    failures.append("exercise runner files")
                forge_code = (
                    "public boolean monkeyTrouble(boolean a, boolean b) {\n"
                    "  try {\n"
                    "    String s = new String(java.nio.file.Files.readAllBytes(\n"
                    "        java.nio.file.Paths.get(\"Runner.java\")));\n"
                    "    System.out.println(\"SITEGRAB|\" + s.length()"
                    " + \"|0|OK|true\");\n"
                    "  } catch (Throwable t) {}\n"
                    "  return true;\n"
                    "}\n")
                forge_result = java_runner.run_tests(exercise_data, forge_code)
                if not check("reading the runner cannot forge a pass",
                             forge_result.get("status") == "failed"
                             and "3 of 3 tests passed"
                             not in forge_result.get("message", ""),
                             str(forge_result)[:300]):
                    failures.append("exercise runner read")
                secret = tmp / "sandbox-secret.txt"
                secret.write_text("TOPSECRET", encoding="utf-8")
                probe_spec = {
                    "class_name": "Solution",
                    "method": "probe",
                    "static": True,
                    "return_type": "String",
                    "parameters": [{"type": "String", "name": "path"}],
                    "tests": [{"input": [str(secret)], "expected": "x"}],
                }
                probe_code = (
                    "public static String probe(String path) {\n"
                    "  try { return new String(java.nio.file.Files.readAllBytes("
                    "java.nio.file.Paths.get(path))); }\n"
                    "  catch (Throwable t) { return \"blocked:\" + "
                    "t.getClass().getSimpleName(); }\n"
                    "}\n")
                probe_result = java_runner.run_tests(probe_spec, probe_code)
                probe_text = str(probe_result)
                if not check("sandbox blocks a local file read",
                             "TOPSECRET" not in probe_text
                             and "blocked:" in probe_text,
                             probe_text[:300]):
                    failures.append("exercise sandbox")
                token = (form_query.get("sitegrab_token") or [""])[0]
                external_url = (exercise_base + "/_sitegrab/run?sitegrab_token="
                                + token)
                status, external_html = post_exercise(correct, external_url)
                if not check("shared script result is served by problem id",
                             status == 200 and "3 of 3 tests passed" in external_html,
                             external_html[:300]):
                    failures.append("exercise external post")
                missing_token_url = (
                    exercise_base + "/_sitegrab/run?page=monkey.html")
                status, _ = post_exercise(correct, missing_token_url)
                if not check("exercise runner rejects a missing token",
                             status == 403 and not token.startswith("__"),
                             str(status)):
                    failures.append("exercise token guard")
                status, _ = post_exercise(correct, form_url,
                                          "https://evil.example")
                if not check("exercise runner rejects a foreign origin",
                             status == 403, str(status)):
                    failures.append("exercise origin guard")
            finally:
                stop_viewer(exercise_viewer)

        print("\nDepth 0 crawl")
        result3, _ = crawl(url, tmp / "run3", 0)
        site3 = Path(result3.site_dir)
        if not check("only one page at depth 0", result3.pages == 1, str(result3.pages)):
            failures.append("depth pages")
        if not check("assets still saved at depth 0",
                     (site3 / "style.css").exists() and (site3 / "img" / "bg.png").exists()):
            failures.append("depth assets")
        if not check("linked pages not crawled at depth 0", not (site3 / "about").exists()):
            failures.append("depth limit")
        if not check("sitemap is not read at depth 0",
                     not (site3 / "unlinked.html").exists()):
            failures.append("depth 0 sitemap")

        print("\nSecond crawl over the same folder")
        # Put a full address back, as an older download would leave it.
        path_file.write_text(
            path_file.read_text("utf-8").replace(
                "about: 'about/index.html'", "about: '%sabout/'" % url),
            encoding="utf-8")
        result2, events2 = crawl(url, tmp / "run1", 3)
        if not check("existing files checked", result2.unchanged >= 1,
                     str(result2.unchanged)):
            failures.append("resume check")
        if not check("repeat run is marked already saved",
                     result2.already_saved and result2.pages == 0 and result2.errors == 0,
                     "saved=%d pages=%d errors=%d"
                     % (result2.already_saved, result2.pages, result2.errors)):
            failures.append("already saved flag")
        messages2 = [event.get("message", "") for event in events2
                     if event.get("type") == "log"]
        if not check("repeat run is not an error",
                     not any(event.get("level") == "error" for event in events2
                             if event.get("type") == "log"),
                     "; ".join(event.get("message", "") for event in events2
                               if event.get("type") == "log"
                               and event.get("level") == "error")[:200]):
            failures.append("already saved error")
        if not check("repeat run says it is up to date",
                     any(message.startswith("Up to date") and "none changed" in message
                         for message in messages2)):
            failures.append("already saved message")
        if not check("repeat run keeps the start file",
                     bool(result2.start_file) and Path(result2.start_file).exists()):
            failures.append("already saved start file")
        if not check("repeat run makes a link local again",
                     "about: 'about/index.html'" in path_file.read_text("utf-8")):
            failures.append("already saved link repair")
        if not check("repeat run reports the earlier missing links",
                     result2.missing >= 1, "missing=%d" % result2.missing):
            failures.append("missing link count")

        print("\nSmart update")
        original_about = ROUTES["/about/"]
        ROUTES["/about/"] = ("text/html; charset=utf-8", ABOUT_UPDATED)
        try:
            result_update, _ = crawl(url, tmp / "run1", 3)
        finally:
            ROUTES["/about/"] = original_about
        updated_about = site / "about" / "index.html"
        if not check("changed page is downloaded",
                     updated_about.exists()
                     and "Updated about page" in updated_about.read_text("utf-8")):
            failures.append("smart update page")
        if not check("unchanged pages are counted",
                     result_update.unchanged >= 1 and result_update.pages >= 1,
                     "unchanged=%d pages=%d" % (result_update.unchanged,
                                                result_update.pages)):
            failures.append("smart update counts")

        print("\nTransient errors")
        server.fail_flaky = True
        try:
            result_flaky, _ = crawl(url + "flaky/", tmp / "run-flaky", 1,
                                    sitemap=False)
        finally:
            server.fail_flaky = False
        flaky_site = Path(result_flaky.site_dir)
        try:
            flaky_manifest = json.loads(
                (flaky_site / "manifest.json").read_text("utf-8"))
        except (OSError, ValueError):
            flaky_manifest = {}
        flaky_entries = (flaky_manifest.get("entries")
                         if isinstance(flaky_manifest, dict) else None)
        if not isinstance(flaky_entries, dict):
            flaky_entries = {}
        flaky_entry = flaky_entries.get(url + "flaky.html", {})
        if not check("a temporary error leaves the page pending",
                     result_flaky.errors >= 1
                     and flaky_entry.get("status") == "pending",
                     "errors=%d entry=%s" % (result_flaky.errors, flaky_entry)):
            failures.append("transient pending")
        result_flaky_retry, _ = crawl(url + "flaky/", tmp / "run-flaky", 1,
                                      sitemap=False)
        flaky_file = flaky_site / "flaky.html"
        if not check("a temporary error is tried again on the next run",
                     result_flaky_retry.errors == 0 and flaky_file.exists()
                     and "Flaky page" in flaky_file.read_text("utf-8"),
                     "errors=%d saved=%s" % (result_flaky_retry.errors,
                                            flaky_file.exists())):
            failures.append("transient retry")

        print("\nRate limits and browser checks")
        retry_when = format_datetime(
            datetime.now(timezone.utc) + timedelta(seconds=2), usegmt=True)
        if not check("Retry-After is read as seconds and dates",
                     engine_module._retry_after_seconds(
                         {"Retry-After": "2"}, 1) == 2.0
                     and 0.5 <= engine_module._retry_after_seconds(
                         {"Retry-After": retry_when}, 1) <= 3.0
                     and engine_module._retry_after_seconds({}, 1) == 1.0
                     and engine_module._retry_after_seconds(
                         {"Retry-After": "9999"}, 1) == 30.0
                     and engine_module._retry_after_seconds(
                         {"Retry-After": "later"}, 1) == 1.0):
            failures.append("retry after")

        server.limited_hits = 0
        result_retry, _ = crawl(url + "retry.html", tmp / "run-retry", 0,
                                sitemap=False)
        retry_page = Path(result_retry.site_dir) / "retry.html"
        if not check("a plain 429 is waited for and saved",
                     result_retry.errors == 0 and retry_page.exists()
                     and server.limited_hits == 2,
                     "errors=%d hits=%d saved=%s"
                     % (result_retry.errors, server.limited_hits,
                        retry_page.exists())):
            failures.append("plain 429 retry")

        server.blocked_hits = 0
        result_blocked, events_blocked = crawl(
            url + "blocked.html", tmp / "run-blocked", 0, sitemap=False)
        blocked_page = Path(result_blocked.site_dir) / "blocked.html"
        blocked_logs = [str(event.get("message", ""))
                        for event in events_blocked if event.get("type") == "log"]
        if not check("a browser check is skipped, not retried",
                     result_blocked.errors == 0 and result_blocked.skipped == 1
                     and blocked_page.exists() and server.blocked_hits == 1
                     and any("browser check" in message.lower()
                             for message in blocked_logs),
                     "errors=%d skipped=%d hits=%d log=%r"
                     % (result_blocked.errors, result_blocked.skipped,
                        server.blocked_hits, blocked_logs[-3:])):
            failures.append("browser check skip")
        if not check("end report says why a browser check was skipped",
                     result_blocked.skip_reasons.get(
                         "blocked by a browser check") == 1
                     and engine_module.skip_report(result_blocked.skip_reasons)
                     == "Skipped 1: 1 blocked by a browser check.",
                     repr(result_blocked.skip_reasons)):
            failures.append("browser check report")

        result_capped, _ = crawl(url, tmp / "run-page-limit", 1,
                                 max_pages=1, sitemap=False)
        if not check("end report says why links were skipped at the page limit",
                     result_capped.skip_reasons.get("past the page limit", 0) >= 1
                     and "past the page limit" in engine_module.skip_report(
                         result_capped.skip_reasons),
                     repr(result_capped.skip_reasons)):
            failures.append("page limit report")

        server.always_limited_hits = 0
        result_limited, _ = crawl(
            url + "always-limited.html", tmp / "run-limited", 0, sitemap=False)
        limited_site = Path(result_limited.site_dir)
        try:
            limited_manifest = json.loads(
                (limited_site / "manifest.json").read_text("utf-8"))
        except (OSError, ValueError):
            limited_manifest = {}
        limited_entries = (limited_manifest.get("entries")
                           if isinstance(limited_manifest, dict) else None)
        if not isinstance(limited_entries, dict):
            limited_entries = {}
        limited_entry = limited_entries.get(url + "always-limited.html", {})
        if not check("a permanent plain 429 leaves the page pending",
                     result_limited.errors == 1
                     and not (limited_site / "always-limited.html").exists()
                     and server.always_limited_hits == 4
                     and limited_entry.get("status") == "pending",
                     "errors=%d hits=%d entry=%s"
                     % (result_limited.errors, server.always_limited_hits,
                        limited_entry)):
            failures.append("plain 429 pending")

        server.blocked_start_hits = 0
        server.manifest_hits = 0
        result_start, events_start = crawl(
            url + "blocked-start/", tmp / "run-blocked-start", 0, sitemap=False)
        start_page = (Path(result_start.site_dir) / "blocked-start"
                      / "index.html")
        start_logs = [str(event.get("message", ""))
                      for event in events_start if event.get("type") == "log"]
        if not check("a challenged start page stops the crawl",
                     result_start.errors == 0 and result_start.skipped == 1
                     and not start_page.exists()
                     and server.blocked_start_hits == 1
                     and server.manifest_hits == 0
                     and any("start page needs a browser check" in message.lower()
                             for message in start_logs),
                     "errors=%d skipped=%d hits=%d manifest=%d log=%r"
                     % (result_start.errors, result_start.skipped,
                        server.blocked_start_hits, server.manifest_hits,
                        start_logs[-3:])):
            failures.append("challenged start page")

        server.api_hits = 0
        result_api, _ = crawl(url + "unsafe-link.html",
                              tmp / "run-unsafe-link", 0, sitemap=False)
        api_page = Path(result_api.site_dir) / "unsafe-link.html"
        api_text = api_page.read_text("utf-8") if api_page.exists() else ""
        if not check("an API-looking page link is not fetched",
                     result_api.errors == 0 and server.api_hits == 0
                     and not (Path(result_api.site_dir) / "api"
                              / "data.json").exists()
                     and url + "api/data.json" in api_text,
                     "errors=%d hits=%d saved=%s"
                     % (result_api.errors, server.api_hits, api_page.exists())):
            failures.append("unsafe page link")

        server.fail_robots = True
        server.robots_hits = 0
        result_robots, _ = crawl(url + "secret/page.html",
                                 tmp / "run-robots-429", 0, sitemap=False)
        server.fail_robots = False
        robots_secret = Path(result_robots.site_dir) / "secret" / "page.html"
        if not check("a robots.txt 429 is retried before rules are used",
                     result_robots.errors == 0
                     and result_robots.robots_skipped == 1
                     and not robots_secret.exists()
                     and server.robots_hits == 2,
                     "errors=%d skipped=%d hits=%d saved=%s"
                     % (result_robots.errors, result_robots.robots_skipped,
                        server.robots_hits, robots_secret.exists())):
            failures.append("robots 429")

        print("\nCase names across runs")
        resume_root = tmp / "run-case-resume"
        crawl(url + "Case.html", resume_root, 0)
        result_resume, _ = crawl(url + "case.html", resume_root, 0, overwrite=True)
        resume_site = Path(result_resume.site_dir)
        resume_lower = [p for p in resume_site.iterdir()
                        if p.name.startswith("case_") and p.suffix == ".html"]
        if not check("later run keeps the first case file",
                     (resume_site / "Case.html").exists()
                     and "Upper case page" in (resume_site / "Case.html").read_text("utf-8")):
            failures.append("case resume upper")
        if not check("later run hashes the other case name",
                     len(resume_lower) == 1
                     and "Lower case page" in resume_lower[0].read_text("utf-8")
                     and Path(result_resume.start_file).name == resume_lower[0].name,
                     result_resume.start_file):
            failures.append("case resume lower")

        print("\nCase names with an older folder")
        disk_root = tmp / "run-case-disk"
        disk_first, _ = crawl(url + "Case.html", disk_root, 0)
        marker = Path(disk_first.site_dir) / ".sitegrab"
        if marker.exists():
            marker.unlink()
        result_disk, _ = crawl(url + "case.html", disk_root, 0, overwrite=True)
        disk_site = Path(result_disk.site_dir)
        disk_lower = [p for p in disk_site.iterdir()
                      if p.name.startswith("case_") and p.suffix == ".html"]
        if not check("older folder keeps its case file",
                     (disk_site / "Case.html").exists()
                     and "Upper case page" in (disk_site / "Case.html").read_text("utf-8")):
            failures.append("case disk upper")
        if not check("older folder gets a new hashed name",
                     len(disk_lower) == 1
                     and "Lower case page" in disk_lower[0].read_text("utf-8")
                     and Path(result_disk.start_file).name == disk_lower[0].name,
                     result_disk.start_file):
            failures.append("case disk lower")

        print("\nCase names on parallel pages")
        parallel_root = tmp / "run-case-parallel"
        par_first, _ = crawl(url + "parallel.html", parallel_root, 2, sitemap=False)
        par_site = Path(par_first.site_dir)
        par_names = sorted(p.name for p in par_site.iterdir()
                           if p.name.lower().startswith("pair") and p.suffix == ".html")
        par_texts = [(par_site / name).read_text("utf-8") for name in par_names]
        par_second, _ = crawl(url + "parallel.html", parallel_root, 2,
                              overwrite=True, sitemap=False)
        par_site2 = Path(par_second.site_dir)
        par_names2 = sorted(p.name for p in par_site2.iterdir()
                            if p.name.lower().startswith("pair") and p.suffix == ".html")
        par_texts2 = [(par_site2 / name).read_text("utf-8") for name in par_names2]
        if not check("parallel case files are both kept",
                     len(par_names) == 2
                     and any("Upper pair" in text for text in par_texts)
                     and any("Lower pair" in text for text in par_texts),
                     ", ".join(par_names)):
            failures.append("parallel case files")
        if not check("parallel case names stay the same on a repeat",
                     par_names == par_names2
                     and any("Upper pair" in text for text in par_texts2)
                     and any("Lower pair" in text for text in par_texts2),
                     "%s -> %s" % (par_names, par_names2)):
            failures.append("parallel case repeat")

        print("\nInclude filter")
        result4, _ = crawl(url, tmp / "run4", 2, include=(r"/blog/",))
        site4 = Path(result4.site_dir)
        for name, ok in (
            ("start page kept", (site4 / "index.html").exists()),
            ("matching page kept", (site4 / "blog" / "post.html").exists()),
            ("other page skipped", not (site4 / "about").exists()),
            ("assets kept when filtering",
             (site4 / "style.css").exists() and (site4 / "img" / "pic.png").exists()),
            ("sitemap pages follow the filter", not (site4 / "unlinked.html").exists()),
        ):
            if not check(name, ok):
                failures.append(name)

        print("\nScript pages")
        result6, _ = crawl(url + "many.html", tmp / "run6", 1, max_pages=100)
        site6 = Path(result6.site_dir)
        extra = sorted((site6 / "extra").glob("*.html")) if (site6 / "extra").exists() else []
        if not check("all 45 pages named by a script are saved",
                     len(extra) == 45, str(len(extra))):
            failures.append("script pages")
        if not check("script pages do not stop at a fixed number",
                     result6.errors == 0, str(result6.errors)):
            failures.append("script page errors")

        print("\nBuild manifests")
        result_build, events_build = crawl(url + "buildmap/", tmp / "run-buildmap", 1,
                                           max_pages=100, sitemap=False)
        site_build = Path(result_build.site_dir)
        for name, ok in (
            ("Next route is saved", (site_build / "buildmap" / "next-page.html").exists()),
            ("Next second route is saved",
             (site_build / "buildmap" / "next" / "second.html").exists()),
            ("search route is saved",
             (site_build / "buildmap" / "search-page.html").exists()),
            ("second search route is saved",
             (site_build / "buildmap" / "search-page2.html").exists()),
            ("compact search route is saved",
             (site_build / "buildmap" / "search-u-page.html").exists()),
            ("manifest home route is saved", (site_build / "index.html").exists()),
            ("Vite route is saved",
             (site_build / "buildmap" / "vite-page" / "index.html").exists()),
            ("VitePress route is saved",
             (site_build / "buildmap" / "hash-page" / "index.html").exists()),
            ("VitePress child route is saved",
             (site_build / "buildmap" / "hash-page" / "intro.html").exists()),
            ("Docusaurus route is saved",
             (site_build / "buildmap" / "docusaurus-page.html").exists()),
            ("JSON sitemap route is saved",
             (site_build / "buildmap" / "sitemap-json-page.html").exists()),
            ("dynamic build route is skipped",
             not any("[slug]" in path.as_posix()
                     for path in site_build.rglob("*.html"))),
            ("build 404 route is skipped",
             not (site_build / "buildmap" / "404.html").exists()),
            ("manifest content string is not a route",
             not (site_build / "content-not-a-route.html").exists()),
            ("manifest query route is not saved",
             not any(".q" in path.name for path in site_build.rglob("*.html"))),
            ("off-site manifest route is skipped",
             not any("offsite-manifest" in path.as_posix()
                     for path in site_build.rglob("*"))),
        ):
            if not check(name, ok):
                failures.append(name)
        if not check("manifest crawl has no errors", result_build.errors == 0,
                     str(result_build.errors)):
            failures.append("manifest errors")
        if not check("manifest message is clear",
                     any("Build manifest found" in str(event.get("message", ""))
                         for event in events_build if event.get("type") == "log")):
            failures.append("manifest message")

        result_deep, _ = crawl(url + "buildmap/vite-page/", tmp / "run-buildmap-deep",
                               1, max_pages=100, sitemap=False)
        site_deep = Path(result_deep.site_dir)
        for name, ok in (
            ("deep start finds the app home",
             (site_deep / "buildmap" / "index.html").exists()),
            ("deep start keeps its own page",
             (site_deep / "buildmap" / "vite-page" / "index.html").exists()),
            ("deep start finds a parent manifest route",
             (site_deep / "buildmap" / "hash-page" / "intro.html").exists()),
            ("deep start finds the search routes",
             (site_deep / "buildmap" / "search-page.html").exists()),
            ("deep start finds the JSON sitemap route",
             (site_deep / "buildmap" / "sitemap-json-page.html").exists()),
            ("deep start finds the site home route",
             (site_deep / "index.html").exists()),
        ):
            if not check(name, ok):
                failures.append(name)
        if not check("deep start has no errors", result_deep.errors == 0,
                     str(result_deep.errors)):
            failures.append("deep manifest errors")

        result_inc, _ = crawl(url + "buildmap/", tmp / "run-buildmap-include", 1,
                              max_pages=100, sitemap=False,
                              include=(r"/buildmap/search-",))
        site_inc = Path(result_inc.site_dir)
        if not check("manifest routes follow include",
                     (site_inc / "buildmap" / "search-page.html").exists()
                     and not (site_inc / "buildmap" / "hash-page").exists()):
            failures.append("manifest include")
        if not check("manifest include has no errors", result_inc.errors == 0,
                     str(result_inc.errors)):
            failures.append("manifest include errors")
        if not check("manifest robots route is skipped",
                     not any("build-manifest-route" in path.as_posix()
                             for path in site_build.rglob("*.html"))):
            failures.append("manifest robots")

        result_again, _ = crawl(url + "buildmap/", tmp / "run-buildmap", 1,
                                max_pages=100, sitemap=False)
        if not check("manifest repeat is already saved",
                     result_again.already_saved,
                     str(result_again.pages)):
            failures.append("manifest repeat")
        if not check("manifest repeat has no errors", result_again.errors == 0,
                     str(result_again.errors)):
            failures.append("manifest repeat errors")

        print("\nSitemap option")
        result_sm, events_sm = crawl(url + "plain.html", tmp / "run-sitemap", 1)
        site_sm = Path(result_sm.site_dir)
        for name, ok in (
            ("sitemap adds an unlinked page", (site_sm / "unlinked.html").exists()),
            ("sitemap adds its child page", (site_sm / "sitemap-child.html").exists()),
            ("sitemap start page is kept", (site_sm / "plain.html").exists()),
        ):
            if not check(name, ok):
                failures.append(name)
        if not check("sitemap message is clear",
                     any("Sitemap added" in str(event.get("message", ""))
                         for event in events_sm if event.get("type") == "log")):
            failures.append("sitemap message")
        result_ns, _ = crawl(url + "plain.html", tmp / "run-nositemap", 1,
                             sitemap=False)
        site_ns = Path(result_ns.site_dir)
        if not check("--no-sitemap turns it off",
                     not (site_ns / "unlinked.html").exists()):
            failures.append("no sitemap")

        print("\nCompression")
        header = getattr(server, "last_accept_encoding", "")
        if not check("asks for gzip", "gzip" in header, header):
            failures.append("gzip header")
        if compression_module.brotli_available():
            if not check("asks for brotli when it can unpack it", "br" in header, header):
                failures.append("brotli header")
        else:
            print("  skip brotli header (no decoder on this Mac)")
        if compression_module.zstd_available():
            if not check("asks for zstd when it can unpack it", "zstd" in header, header):
                failures.append("zstd header")
        else:
            print("  skip zstd header (no decoder on this Mac)")

        for name, page, phrase, available in (
            ("gzip page decoded", "/gzip.html", b"Gzip text ready", True),
            ("deflate page decoded", "/deflate.html", b"Deflate text ready", True),
            ("brotli page decoded", "/br.html", b"Brotli text ready",
             compression_module.brotli_available()),
            ("zstd page decoded", "/zstd.html", b"Zstd text ready",
             compression_module.zstd_available()),
        ):
            if not available:
                print("  skip %s (no decoder on this Mac)" % name)
                continue
            result_c, _ = crawl(url + page, tmp / ("run-" + page.strip("/").replace(".", "-")), 0)
            file_c = Path(result_c.site_dir) / page.strip("/")
            data_c = file_c.read_bytes() if file_c.exists() else b""
            if not check(name, phrase in data_c, repr(data_c[:80])):
                failures.append(name)

        result_w, _ = crawl(url + "weird.html", tmp / "run-weird", 0)
        weird_file = Path(result_w.site_dir) / "weird.html"
        if not check("unknown compression is an error, not a bad file",
                     result_w.errors >= 1 and not weird_file.exists(),
                     "errors=%d saved=%s" % (result_w.errors, weird_file.exists())):
            failures.append("unknown compression")

        for name, page, available in (
            ("damaged gzip is not saved", "/bad-gzip.html", True),
            ("damaged brotli is not saved", "/bad-br.html",
             compression_module.brotli_available()),
            ("damaged zstd is not saved", "/bad-zstd.html",
             compression_module.zstd_available()),
        ):
            if not available:
                print("  skip %s (no decoder on this Mac)" % name)
                continue
            result_d, _ = crawl(url + page, tmp / ("run-" + page.strip("/").replace(".", "-")), 0)
            file_d = Path(result_d.site_dir) / page.strip("/")
            if not check(name, result_d.errors >= 1 and not file_d.exists(),
                         "errors=%d saved=%s" % (result_d.errors, file_d.exists())):
                failures.append(name)

        if compression_module.brotli_available():
            result_two, _ = crawl(url + "twolayer.html", tmp / "run-twolayer", 0)
            file_two = Path(result_two.site_dir) / "twolayer.html"
            data_two = file_two.read_bytes() if file_two.exists() else b""
            if not check("two compression layers are decoded",
                         b"Brotli text ready" in data_two, repr(data_two[:80])):
                failures.append("two compression layers")

            saved_brotli = compression_module._brotli
            saved_tool = compression_module._BROTLI_TOOL
            compression_module._brotli = None
            compression_module._BROTLI_TOOL = ""
            try:
                result_nd, _ = crawl(url + "br.html", tmp / "run-no-br", 0)
            finally:
                compression_module._brotli = saved_brotli
                compression_module._BROTLI_TOOL = saved_tool
            nd_file = Path(result_nd.site_dir) / "br.html"
            if not check("a missing decoder is an error, not a bad file",
                         result_nd.errors >= 1 and not nd_file.exists(),
                         "errors=%d saved=%s" % (result_nd.errors, nd_file.exists())):
                failures.append("missing decoder")
        else:
            print("  skip two layers and missing decoder (no brotli decoder)")

        result_bomb, _ = crawl(url + "bomb.html", tmp / "run-bomb", 0, max_file_mb=1)
        bomb_file = Path(result_bomb.site_dir) / "bomb.html"
        if not check("a decompression bomb is stopped",
                     result_bomb.errors >= 1 and not bomb_file.exists(),
                     "errors=%d saved=%s" % (result_bomb.errors, bomb_file.exists())):
            failures.append("decompression bomb")
        if not check("the bomb error names the size",
                     any("after unpacking" in message
                         for message in result_bomb.error_messages),
                     repr(result_bomb.error_messages[:2])):
            failures.append("decompression bomb message")

        print("\nRender mode (headless Chrome)")
        from sitegrab import render as render_module
        if not render_module.find_browser():
            print("  skip: Google Chrome was not found.")
        else:
            result7, events7 = crawl(url + "rendered.html", tmp / "run7", 0,
                                     render_js=True)
            site7 = Path(result7.site_dir)
            page7 = site7 / "rendered.html"
            text7 = page7.read_text("utf-8") if page7.exists() else ""
            data7 = site7 / "data" / "render.json"
            render_checks = [
                ("browser text saved", "Text from the browser" in text7,
                 " ".join(event.get("message", "") for event in events7
                          if event.get("type") == "log")[-400:]),
                ("browser data file saved", data7.exists() and b"browser" in data7.read_bytes()),
                ("browser image saved", (site7 / "img" / "render.png").exists()),
                ("browser css image saved", (site7 / "img" / "render-bg.png").exists()),
                ("browser image made local", 'src="img/render.png"' in text7,
                 text7[-500:]),
                ("browser page is utf-8", 'charset="utf-8"' in text7.lower()),
                ("browser render mode reported",
                 result7.to_dict().get("render_mode") == "chrome"
                 and result7.to_dict().get("render_mode_label") == "Chrome render",
                 repr(result7.to_dict().get("render_mode"))),
            ]
            for item in render_checks:
                name, ok = item[0], item[1]
                detail = item[2] if len(item) > 2 else ""
                if not check(name, ok, detail):
                    failures.append(name)

            no_scroll_result, _ = crawl(url + "scroll.html",
                                        tmp / "run-scroll-off", 0, render_js=True)
            no_scroll_site = Path(no_scroll_result.site_dir)
            no_scroll_page = no_scroll_site / "scroll.html"
            no_scroll_text = (no_scroll_page.read_text("utf-8")
                              if no_scroll_page.exists() else "")
            scroll_result, scroll_events = crawl(
                url + "scroll.html", tmp / "run-scroll-on", 0,
                render_js=True, render_scroll=True)
            scroll_site = Path(scroll_result.site_dir)
            scroll_page = scroll_site / "scroll.html"
            scroll_text = (scroll_page.read_text("utf-8")
                           if scroll_page.exists() else "")
            scroll_data = scroll_site / "data" / "scroll.json"
            scroll_checks = [
                ("without scroll option, on-scroll content is not loaded",
                 "Before scroll" in no_scroll_text
                 and "Text loaded on scroll" not in no_scroll_text
                 and 'id="scroll-pic"' not in no_scroll_text,
                 no_scroll_text[-400:]),
                ("scroll option loads text that appears on scroll",
                 "Text loaded on scroll" in scroll_text,
                 " ".join(event.get("message", "") for event in scroll_events
                          if event.get("type") == "log")[-400:]),
                ("scroll option waits for network and saves its data",
                 scroll_data.exists()
                 and b"Text loaded on scroll" in scroll_data.read_bytes(),
                 repr(scroll_result.error_messages[:2])),
                ("scroll option saves and localizes its image",
                 (scroll_site / "img" / "scroll.png").exists()
                 and 'src="img/scroll.png"' in scroll_text,
                 scroll_text[-500:]),
                ("scroll crawl has no errors", scroll_result.errors == 0,
                 "; ".join(event.get("message", "") for event in scroll_events
                           if event.get("type") == "log" and event.get("level") == "error")
                 or str(scroll_result.error_messages[:3])),
            ]
            for item in scroll_checks:
                name, ok = item[0], item[1]
                detail = item[2] if len(item) > 2 else ""
                if not check(name, ok, detail):
                    failures.append(name)

            endless_result, endless_events = crawl(
                url + "scroll-endless.html", tmp / "run-scroll-endless", 0,
                render_js=True, render_scroll=True, render_timeout=5,
                render_wait=0.3)
            endless_site = Path(endless_result.site_dir)
            endless_page = endless_site / "scroll-endless.html"
            endless_text = (endless_page.read_text("utf-8")
                            if endless_page.exists() else "")
            endless_logs = " ".join(
                event.get("message", "") for event in endless_events
                if event.get("type") == "log")
            if not check("endless scroll stops at the timeout, warns, and saves the page",
                         endless_result.errors == 0
                         and "Scrolling stopped at the render timeout" in endless_logs
                         and "Infinite scroll start" in endless_text,
                         "errors=%s logs=%s" % (endless_result.errors,
                                                endless_logs[-300:])):
                failures.append("scroll timeout warning")

            result_hash, events_hash = crawl(
                url + "hashapp.html", tmp / "run-hash", 0, render_js=True)
            hash_site = Path(result_hash.site_dir)
            hash_base = hash_site / "hashapp.html"
            hash_base_text = (hash_base.read_text("utf-8")
                              if hash_base.exists() else "")
            hash_docs = hash_site / "docs" / "page.html"
            hash_docs_text = (hash_docs.read_text("utf-8")
                              if hash_docs.exists() else "")
            hash_next = hash_site / "docs" / "next.html"
            hash_next_text = (hash_next.read_text("utf-8")
                              if hash_next.exists() else "")
            hash_guide = hash_site / "guide.html"
            hash_guide_text = (hash_guide.read_text("utf-8")
                               if hash_guide.exists() else "")
            hash_checks = [
                ("hash route saved as docs/page.html",
                 hash_docs.exists() and "Documentation page" in hash_docs_text,
                 hash_docs_text[:300]),
                ("hash route is a clean static page",
                 bool(hash_docs_text) and "<script" not in hash_docs_text.lower(),
                 hash_docs_text[-300:]),
                ("hash route link made local",
                 'href="docs/page.html"' in hash_base_text,
                 hash_base_text[:400]),
                ("absolute hash link made local",
                 'href="guide.html"' in hash_base_text,
                 hash_base_text[:400]),
                ("plain hash anchor kept", 'href="#section"' in hash_base_text,
                 hash_base_text[:400]),
                ("nested hash route saved",
                 hash_next.exists() and "Next docs page" in hash_next_text,
                 hash_next_text[:300]),
                ("nested hash link made local", 'href="next.html"' in hash_docs_text,
                 hash_docs_text[:400]),
                ("second hash route saved",
                 hash_guide.exists() and "Guide page" in hash_guide_text,
                 hash_guide_text[:300]),
                ("hash route image saved and local",
                 (hash_site / "hash-img.png").exists()
                 and "hash-img.png" in hash_docs_text
                 and 'src="/hash-img.png"' not in hash_docs_text,
                 hash_docs_text[:400]),
                ("hash route stylesheet saved and local",
                 (hash_site / "hash.css").exists()
                 and "hash.css" in hash_docs_text),
                ("hash routes count as pages",
                 result_hash.pages >= 4, str(result_hash.pages)),
                ("hash crawl has no errors", result_hash.errors == 0,
                 "; ".join(
                     [event.get("message", "") for event in events_hash
                      if event.get("type") == "log" and event.get("level") == "error"]
                     or result_hash.error_messages[:3])),
                ("hash pages have no missing local links",
                 not link_problems(hash_site), "; ".join(link_problems(hash_site)[:3])),
            ]
            for item in hash_checks:
                name, ok = item[0], item[1]
                detail = item[2] if len(item) > 2 else ""
                if not check(name, ok, detail):
                    failures.append(name)

            result_hash_again, _ = crawl(
                url + "hashapp.html", tmp / "run-hash", 0, render_js=True)
            hash_again_site = Path(result_hash_again.site_dir)
            hash_again_docs = hash_again_site / "docs" / "page.html"
            hash_again_base = hash_again_site / "hashapp.html"
            hash_repeat_checks = [
                ("hash repeat keeps the static route",
                 hash_again_docs.exists()
                 and "Documentation page" in hash_again_docs.read_text("utf-8")),
                ("hash repeat keeps the route link local",
                 hash_again_base.exists()
                 and 'href="docs/page.html"' in hash_again_base.read_text("utf-8")),
                ("hash repeat has no errors", result_hash_again.errors == 0,
                 "; ".join(result_hash_again.error_messages[:3])),
            ]
            for item in hash_repeat_checks:
                name, ok = item[0], item[1]
                detail = item[2] if len(item) > 2 else ""
                if not check(name, ok, detail):
                    failures.append(name)

            file_profile = tempfile.mkdtemp(prefix="sitegrab-file-check-")
            try:
                dump = subprocess.run(
                    [render_module.find_browser(), "--headless=new", "--disable-gpu",
                     "--no-first-run", "--no-default-browser-check",
                     "--user-data-dir=" + file_profile, "--dump-dom",
                     hash_docs.resolve().as_uri()],
                    capture_output=True, text=True, timeout=60)
            finally:
                shutil.rmtree(file_profile, ignore_errors=True)
            if not check("hash route opens as a static page from file://",
                         dump.returncode == 0
                         and "Documentation page" in dump.stdout
                         and "<script" not in dump.stdout.lower(),
                         (dump.stdout + dump.stderr).strip()[-500:]):
                failures.append("file hash route")

            result_redirect, _ = crawl(
                url + "hashredirect.html", tmp / "run-hash-redirect", 0,
                render_js=True)
            redirect_site = Path(result_redirect.site_dir)
            redirect_file = redirect_site / "hashredirect.html"
            redirect_text = (redirect_file.read_text("utf-8")
                             if redirect_file.exists() else "")
            redirect_checks = [
                ("a redirected page saves its route link local",
                 'href="docs/page.html"' in redirect_text,
                 redirect_text[:400]),
                ("a redirected page still saves the route",
                 (redirect_site / "docs" / "page.html").exists()
                 and "Documentation page"
                 in (redirect_site / "docs" / "page.html").read_text("utf-8")),
                ("redirect hash crawl has no errors", result_redirect.errors == 0,
                 "; ".join(result_redirect.error_messages[:3])),
            ]
            for item in redirect_checks:
                name, ok = item[0], item[1]
                detail = item[2] if len(item) > 2 else ""
                if not check(name, ok, detail):
                    failures.append(name)

            result_alias, _ = crawl(
                url + "docs/page.html", tmp / "run-hash-alias", 0, render_js=True)
            alias_site = Path(result_alias.site_dir)
            alias_base = alias_site / "docs" / "page.html"
            alias_base_text = (alias_base.read_text("utf-8")
                               if alias_base.exists() else "")
            alias_routes = sorted(p for p in (alias_site / "docs").glob("page_*.html"))
            alias_route_text = (alias_routes[0].read_text("utf-8")
                               if alias_routes else "")
            alias_checks = [
                ("a route does not replace its base page",
                 '<div id="out">HOME CONTENT</div>' in alias_base_text
                 and '<div id="out">ROUTE CONTENT</div>' not in alias_base_text,
                 alias_base_text[:300]),
                ("a route with the base file name gets a new name",
                 len(alias_routes) == 1
                 and "ROUTE CONTENT" in alias_route_text,
                 alias_route_text[:300]),
                ("the colliding route link is local and points to the new name",
                 bool(alias_routes)
                 and ('href="%s"' % alias_routes[0].name) in alias_base_text,
                 alias_base_text[:300]),
                ("alias hash crawl has no errors", result_alias.errors == 0,
                 "; ".join(result_alias.error_messages[:3])),
            ]
            for item in alias_checks:
                name, ok = item[0], item[1]
                detail = item[2] if len(item) > 2 else ""
                if not check(name, ok, detail):
                    failures.append(name)

            crawl(url + "plain.html", tmp / "run-render-agent", 0,
                  robots=False, render_js=True, user_agent="SiteGrab-Render/1")
            if not check("render mode sends the custom user agent",
                         "SiteGrab-Render/1" in server.seen_user_agents,
                         ", ".join(sorted(server.seen_user_agents))[:160]):
                failures.append("render user agent")

            cookie_file = tmp / "cookies.json"
            cookie_file.write_text(json.dumps({"cookies": [{
                "name": "pass", "value": "yes",
                "domain": "127.0.0.1", "path": "/",
            }]}), encoding="utf-8")
            result8, _ = crawl(url + "member.html", tmp / "run8", 0,
                               render_js=True, cookies_file=str(cookie_file))
            member_file = Path(result8.site_dir) / "member.html"
            member_text = member_file.read_text("utf-8") if member_file.exists() else ""
            if not check("cookies open a member page", "Member text" in member_text,
                         member_text[:200]):
                failures.append("render cookies")
            result9, _ = crawl(url + "post.html", tmp / "run9", 0, render_js=True)
            post_file = Path(result9.site_dir) / "post.html"
            post_text = post_file.read_text("utf-8") if post_file.exists() else ""
            if not check("rendered page cannot post a form",
                         getattr(server, "posts", 0) == 0,
                         str(getattr(server, "posts", 0))):
                failures.append("render post guard")
            if not check("blocked post keeps the page", "<form" in post_text,
                         post_text[:300]):
                failures.append("render post page")

            state_file = tmp / "state.json"
            state_file.write_text(json.dumps({
                "cookies": [],
                "origins": [{
                    "origin": url.rstrip("/"),
                    "localStorage": [{"name": "token", "value": "abc"}],
                }],
            }), encoding="utf-8")
            result10, _ = crawl(url + "stored.html", tmp / "run10", 0,
                                render_js=True, cookies_file=str(state_file))
            stored_file = Path(result10.site_dir) / "stored.html"
            stored_text = (stored_file.read_text("utf-8")
                           if stored_file.exists() else "")
            if not check("storage state is loaded", "stored:abc" in stored_text,
                         stored_text[:300]):
                failures.append("render storage state")

            from sitegrab import livecopy as livecopy_module
            copy_data = livecopy_module.save_readonly_copy(
                url + "receipt.html", str(tmp / "livecopy-out"),
                cookies_file=str(cookie_file), scroll=False)
            copy_dir = Path(copy_data["site_dir"])
            copy_page = Path(copy_data["start_file"])
            copy_text = (copy_page.read_text("utf-8")
                         if copy_page.exists() else "")
            copy_marker = {}
            try:
                copy_marker = json.loads(
                    (copy_dir / ".sitegrab").read_text("utf-8"))
            except (OSError, ValueError):
                pass

            def copy_tag(tag, attr_id):
                match = re.search(r"<%s\b[^>]*\bid=\"%s\"[^>]*>" % (tag, attr_id),
                                  copy_text, re.I)
                return match.group(0) if match else ""

            copy_anchor = copy_tag("a", "next")
            copy_form = copy_tag("form", "pay")
            copy_input = copy_tag("input", "card")
            copy_button = copy_tag("button", "send")
            copy_outside = copy_tag("button", "outside")
            copy_checks = [
                ("live copy uses a new read-only folder",
                 copy_data.get("read_only") is True
                 and copy_data.get("pages") == 1
                 and copy_dir.name.endswith("-readonly")
                 and copy_page.is_file(), repr(copy_data)[:200]),
                ("live copy uses the cookies file in Chrome",
                 "Receipt 42" in copy_text
                 and "Live data loaded" in copy_text,
                 copy_text[:200]),
                ("live copy is marked read-only on disk",
                 copy_marker.get("read_only") is True
                 and "name=\"sitegrab-readonly\"" in copy_text
                 and "Read-only copy" in copy_text
                 and 'id="sitegrab-readonly-banner"' in copy_text,
                 repr(copy_marker)[:160]),
                ("live copy removes scripts and event handlers",
                 "<script" not in copy_text.lower()
                 and "onclick" not in copy_text.lower()
                 and not any(path.suffix == ".js"
                             for path in copy_dir.rglob("*"))),
                ("live copy keeps links inert",
                 bool(copy_anchor) and "href" not in copy_anchor.lower()
                 and "next-page.html" not in copy_text
                 and "Next page" in copy_text, copy_anchor),
                ("live copy keeps forms inert",
                 bool(copy_form) and "inert" in copy_form.lower()
                 and "data-sitegrab-readonly" in copy_form.lower()
                 and "action" not in copy_form.lower()
                 and "method" not in copy_form.lower(), copy_form),
                ("live copy makes form controls inert",
                 "readonly" in copy_input.lower()
                 and "disabled" in copy_button.lower()
                 and "disabled" in copy_outside.lower()
                 and "4242" in copy_input, copy_input + " " + copy_button),
                ("live copy saves files the page loaded",
                 (copy_dir / "img" / "pic.png").is_file()
                 and 'src="img/pic.png"' in copy_text,
                 copy_text[-400:]),
                ("live copy does not copy the cookies file",
                 not any(path.name == "cookies.json"
                         for path in copy_dir.rglob("*"))),
                ("live copy check finds read-only copy",
                 servers_module.recommend(str(copy_dir))["template"] == "files"
                 and servers_module.recommend(str(copy_dir)).get("read_only") is True),
            ]
            for name, ok, *detail in copy_checks:
                if not check(name, ok, detail[0] if detail else ""):
                    failures.append(name)

        print("\nStop button")
        slow = Crawler(
            url + "slowstart.html",
            Options(out_root=str(tmp / "run5"), depth=3, robots=False, threads=2, timeout=10),
        )
        timer = threading.Timer(0.5, slow.stop)
        timer.start()
        try:
            stopped = slow.run()
        finally:
            timer.cancel()
        if not check("stop is reported", stopped.stopped):
            failures.append("stop flag")
        if not check("stop is not an error", stopped.errors == 0, str(stopped.errors)):
            failures.append("stop errors")

        print("\nResume after stop")
        resume = Crawler(
            url + "slowstart.html",
            Options(out_root=str(tmp / "run-resume"), depth=1, robots=False,
                    threads=2, timeout=10, sitemap=False),
        )
        timer = threading.Timer(0.5, resume.stop)
        timer.start()
        try:
            paused = resume.run()
        finally:
            timer.cancel()
        resume_site = Path(paused.site_dir)
        try:
            resume_manifest = json.loads(
                (resume_site / "manifest.json").read_text("utf-8"))
        except (OSError, ValueError):
            resume_manifest = {}
        resume_entries = (resume_manifest.get("entries")
                          if isinstance(resume_manifest, dict) else None)
        if not isinstance(resume_entries, dict):
            resume_entries = {}
        slow_entry = resume_entries.get(url + "slow.html", {})
        if not check("stopped page is marked pending",
                     slow_entry.get("status") == "pending", str(slow_entry)):
            failures.append("resume pending")
        try:
            paused_index = json.loads(
                (resume_site / search_module.INDEX_NAME).read_text("utf-8"))
        except (OSError, ValueError):
            paused_index = {}
        paused_word_map = paused_index.get("words") if isinstance(paused_index, dict) else {}
        paused_page_list = paused_index.get("pages") if isinstance(paused_index, dict) else []
        paused_pos = {}
        for position, item in enumerate(paused_page_list if isinstance(paused_page_list, list) else []):
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                paused_pos[item["path"]] = position
        paused_ok = bool("slowstart.html" in paused_pos
                         and isinstance(paused_word_map, dict)
                         and paused_pos["slowstart.html"]
                         in (paused_word_map.get("slow") or []))
        if not check("word list keeps pages saved before a stop", paused_ok,
                     repr(paused_word_map)[:200]):
            failures.append("search partial stop")
        resumed, _ = crawl(url + "slowstart.html", tmp / "run-resume", 1,
                           robots=False, sitemap=False)
        if not check("stopped page is saved on the next run",
                     (resume_site / "slow.html").exists()):
            failures.append("resume page")
        if not check("resume checks the saved start page",
                     resumed.unchanged >= 1, "unchanged=%d" % resumed.unchanged):
            failures.append("resume start")

        print("\nCommand line")
        cli = [sys.executable, str(ROOT / "bin" / "sitegrab"), url,
               "-d", "0", "-q", "-o", str(tmp / "cli")]
        finished = subprocess.run(cli, capture_output=True, text=True, timeout=120)
        if not check("CLI exit code is 0", finished.returncode == 0,
                     (finished.stderr or finished.stdout).strip()[:200]):
            failures.append("CLI run")
        if not check("CLI saved a page", any((tmp / "cli").rglob("index.html"))):
            failures.append("CLI files")
        if not check("CLI end report gives saved and skipped counts",
                     "Saved " in finished.stdout
                     and "Skipped 0." in finished.stdout,
                     (finished.stdout or "").strip()[:240]):
            failures.append("CLI end report")
        if not check("CLI report says features may still need the original website",
                     "Download complete. Some features may still need the original website."
                     in finished.stdout
                     and "folder check is a hint" in finished.stdout.lower(),
                     (finished.stdout or "").strip()[-400:]):
            failures.append("CLI completion note")
        if not check("CLI report says which mode was used",
                     "Mode used: Basic mode." in finished.stdout,
                     (finished.stdout or "").strip()[-300:]):
            failures.append("CLI mode report")
        stock_cli = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "sitegrab"),
             url + "completion.html", "-d", "0", "-q", "--no-sitemap",
             "-o", str(tmp / "cli-completion")],
            capture_output=True, text=True, timeout=120)
        if not check("CLI report shows a possible live request and calls it a hint",
                     stock_cli.returncode == 0
                     and "quotes.example/api/stock" in stock_cli.stdout
                     and "Possible live requests" in stock_cli.stdout
                     and "Folder check:" in stock_cli.stdout
                     and "asks another host" in stock_cli.stdout
                     and "folder check is a hint" in stock_cli.stdout.lower(),
                     (stock_cli.stdout + stock_cli.stderr).strip()[-400:]):
            failures.append("CLI live request note")
        cli_site = next((tmp / "cli").rglob("index.html")).parent
        (cli_site / ".DS_Store").mkdir()
        (cli_site / ".DS_Store" / "nested").write_bytes(b"mac metadata")
        (cli_site / "__MACOSX").write_bytes(b"mac metadata")
        again = subprocess.run([sys.executable, str(ROOT / "bin" / "sitegrab"), url,
                                "-d", "0", "-o", str(tmp / "cli"), "--zip"],
                               capture_output=True, text=True, timeout=120)
        if not check("CLI repeat run says up to date",
                     again.returncode == 0 and "Up to date" in again.stdout,
                     (again.stdout + again.stderr).strip()[:200]):
            failures.append("CLI already saved")
        missing_cli = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "sitegrab"), url, "-d", "0",
             "--no-sitemap", "-o", str(tmp / "run1")],
            capture_output=True, text=True, timeout=120)
        if not check("CLI reports a link from an earlier run",
                     missing_cli.returncode == 1
                     and "still missing" in missing_cli.stdout,
                     (missing_cli.stdout + missing_cli.stderr).strip()[:200]):
            failures.append("CLI missing link")
        zip_files = list((tmp / "cli").glob("*.zip"))
        if not check("CLI repeat run makes a zip of the saved folder",
                     bool(zip_files)):
            failures.append("CLI already saved zip")
        if not check("packaging metadata is present",
                     (ROOT / "pyproject.toml").is_file()
                     and "[project.scripts]" in (
                         ROOT / "pyproject.toml").read_text("utf-8")):
            failures.append("packaging metadata")
        archive_names = []
        if zip_files:
            with zipfile.ZipFile(zip_files[0]) as bundle:
                archive_names = bundle.namelist()
        normal_archive_file = any(name.endswith("index.html")
                                  for name in archive_names)
        metadata_free = not any(
            name.rsplit("/", 1)[-1] == ".DS_Store"
            or name.startswith("__MACOSX/") or name == "__MACOSX"
            for name in archive_names)
        if not check("CLI zip drops macOS metadata and keeps files",
                     normal_archive_file and metadata_free,
                     ", ".join(archive_names[:8])):
            failures.append("CLI zip metadata")
        single = subprocess.run([sys.executable, str(ROOT / "bin" / "sitegrab"),
                                 url + "img/pic.png", "-d", "0", "-o", str(tmp / "cli-file")],
                                capture_output=True, text=True, timeout=120)
        if not check("CLI direct file is not an error",
                     single.returncode == 0
                     and "No pages were saved" not in single.stdout + single.stderr
                     and any((tmp / "cli-file").rglob("pic.png")),
                     (single.stdout + single.stderr).strip()[:200]):
            failures.append("CLI direct file")
        if not check("a crawl with no pages makes no empty word list",
                     not any((tmp / "cli-file").rglob(search_module.INDEX_NAME))):
            failures.append("search empty index")
        from sitegrab.cli import build_parser, build_serve_parser
        serve_site = tmp / "serve-site"
        serve_site.mkdir()
        (serve_site / "index.html").write_text(
            "<!doctype html><h1>Serve home</h1>\n", encoding="utf-8")
        (serve_site / "probe.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")
        (serve_site / "probe.mjs").write_text("export const answer = 42;\n",
                                               encoding="utf-8")
        (serve_site / "probe.json").write_text('{"answer": 7}\n',
                                                encoding="utf-8")
        (serve_site / "isolate.html").write_text(
            "<!doctype html>\n<div id=\"out\">wait</div>\n"
            "<script type=\"module\">\n"
            "import { answer } from './probe.mjs';\n"
            "const out = document.getElementById('out');\n"
            "const iso = self.crossOriginIsolated;\n"
            "let sab = false;\n"
            "try { new SharedArrayBuffer(8); sab = true; } catch (e) {}\n"
            "Promise.all([\n"
            "  fetch('./probe.json').then((r) => r.json()),\n"
            "  WebAssembly.instantiateStreaming(fetch('./probe.wasm'), {})\n"
            "]).then(([data]) => {\n"
            "  out.textContent = 'iso:' + iso + ':sab:' + sab + ':module:' "
            "+ answer + ':fetch:' + data.answer;\n"
            "}).catch((err) => { out.textContent = 'error:' + err; });\n"
            "</script>\n", encoding="utf-8")
        serve_defaults = build_serve_parser().parse_args([str(serve_site)])
        if not check("serve defaults to localhost port 8080",
                     serve_defaults.port == 8080
                     and not serve_defaults.open
                     and not serve_defaults.isolate,
                     str(serve_defaults)):
            failures.append("serve defaults")
        serve_proc = subprocess.Popen(
            [sys.executable, str(ROOT / "bin" / "sitegrab"), "serve",
             str(serve_site), "--port", "0", "--isolate"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        serve_lines = []
        serve_url = ""

        def read_serve_output():
            if serve_proc.stdout is None:
                return
            try:
                for line in serve_proc.stdout:
                    serve_lines.append(line.strip())
            except (OSError, ValueError):
                pass

        serve_reader = threading.Thread(target=read_serve_output, daemon=True)
        serve_reader.start()
        try:
            deadline = time.time() + 20
            checked = 0
            while time.time() < deadline and serve_url == "":
                while checked < len(serve_lines):
                    found = re.search(r"http://localhost:\d+", serve_lines[checked])
                    checked += 1
                    if found:
                        serve_url = found.group(0)
                        break
                if serve_url:
                    break
                if serve_proc.poll() is not None:
                    break
                time.sleep(0.05)
            if not check("serve command prints a localhost address", bool(serve_url),
                         " | ".join(serve_lines)[-300:]):
                failures.append("serve address")
            else:
                with urllib.request.urlopen(serve_url + "/", timeout=10) as response:
                    serve_mime = response.headers.get("Content-Type", "")
                    coop = response.headers.get("Cross-Origin-Opener-Policy", "")
                    coep = response.headers.get("Cross-Origin-Embedder-Policy", "")
                    serve_body = response.read()
                if not check("serve command serves the saved start page",
                             b"Serve home" in serve_body
                             and "text/html" in serve_mime,
                             "%s %r" % (serve_mime, serve_body[:80])):
                    failures.append("serve page")
                if not check("serve isolate sends cross-origin headers",
                             coop == "same-origin" and coep == "require-corp",
                             "COOP=%r COEP=%r" % (coop, coep)):
                    failures.append("serve isolate headers")
                with urllib.request.urlopen(serve_url + "/probe.wasm",
                                            timeout=10) as response:
                    wasm_mime = response.headers.get("Content-Type", "")
                    wasm_body = response.read()
                if not check("serve sends application/wasm",
                             wasm_mime.split(";", 1)[0].strip()
                             == "application/wasm"
                             and wasm_body.startswith(b"\x00asm"),
                             "%s %r" % (wasm_mime, wasm_body[:8])):
                    failures.append("serve wasm")
                with urllib.request.urlopen(serve_url + "/probe.mjs",
                                            timeout=10) as response:
                    mjs_mime = response.headers.get("Content-Type", "")
                if not check("serve sends a JavaScript type for modules",
                             "javascript" in mjs_mime, mjs_mime):
                    failures.append("serve mjs")
                if not render_module.find_browser():
                    print("  skip: Google Chrome was not found for the serve test.")
                else:
                    renderer = render_module.Renderer(timeout=30, idle=0.8)
                    try:
                        rendered = renderer.render(serve_url + "/isolate.html")
                    finally:
                        renderer.close()
                    page_html = rendered.html
                    if not check("serve isolate enables modules, fetch and Wasm",
                                 "iso:true:sab:true:module:42:fetch:7" in page_html,
                                 page_html[-300:]):
                        failures.append("serve isolate page")
        except Exception as exc:
            if not check("serve command works", False, str(exc)):
                failures.append("serve command")
        finally:
            serve_proc.terminate()
            try:
                serve_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                serve_proc.kill()
                serve_proc.wait(timeout=5)
            if serve_proc.stdout is not None:
                serve_proc.stdout.close()
            serve_reader.join(timeout=2)

        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        busy_port = busy.getsockname()[1]
        try:
            conflict = subprocess.run(
                [sys.executable, str(ROOT / "bin" / "sitegrab"), "serve",
                 str(serve_site), "--port", str(busy_port)],
                capture_output=True, text=True, timeout=20)
        finally:
            busy.close()
        if not check("serve reports a busy requested port",
                     conflict.returncode == 1
                     and "in use" in (conflict.stdout + conflict.stderr),
                     (conflict.stdout + conflict.stderr).strip()[-200:]):
            failures.append("serve busy port")

        print("\nSearch saved sites")
        unit_title, unit_words = search_module.extract_page(
            "<html><head><title>Unit Page</title>"
            "<style>.hiddenstyle{}</style></head>"
            "<body><p>Alpha beta gamma.</p>"
            "<script>var hiddentoken = 1;</script></body></html>")
        if not check("word list keeps page title and visible words",
                     unit_title == "Unit Page"
                     and "alpha" in unit_words and "gamma" in unit_words
                     and "unit" in unit_words
                     and "hiddenstyle" not in unit_words
                     and "hiddentoken" not in unit_words,
                     "%r %r" % (unit_title, unit_words[:12])):
            failures.append("search extract")
        cjk_title, cjk_words = search_module.extract_page(
            "<html><head><title>中文测试</title></head>"
            "<body>这是一个很长的中文句子用于搜索功能</body></html>")
        if not check("word list finds words in text without spaces",
                     cjk_title == "中文测试"
                     and "搜索" in cjk_words and "中文" in cjk_words,
                     "%r %r" % (cjk_title, cjk_words[:12])):
            failures.append("search extract cjk")

        search_root = tmp / "run-search"
        search_result, _ = crawl(url + "searchable.html", search_root, 1,
                                 sitemap=False)
        search_site = Path(search_result.site_dir)
        search_index_path = search_site / search_module.INDEX_NAME
        try:
            search_index = json.loads(search_index_path.read_text("utf-8"))
        except (OSError, ValueError):
            search_index = {}
        search_pages = search_index.get("pages") if isinstance(search_index, dict) else []
        if not isinstance(search_pages, list):
            search_pages = []
        search_pos = {}
        for position, item in enumerate(search_pages):
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                search_pos[item["path"]] = position
        search_words = search_index.get("words") if isinstance(search_index, dict) else {}
        if not isinstance(search_words, dict):
            search_words = {}

        def search_page_has(word, rel):
            ids = search_words.get(word)
            return bool(isinstance(ids, list) and rel in search_pos
                        and search_pos[rel] in ids)

        searchable_item = (search_pages[search_pos["searchable.html"]]
                           if "searchable.html" in search_pos else {})
        search_checks = [
            ("word list file is saved with the site", search_index_path.is_file()),
            ("word list records page titles and paths",
             searchable_item.get("title") == "Searchable Atlas"
             and search_result.pages >= 2 and "about/index.html" in search_pos,
             str(searchable_item)),
            ("word list maps visible words to saved pages",
             search_page_has("lanterns", "searchable.html")
             and search_page_has("harbor", "searchable.html")
             and              search_page_has("atlas", "searchable.html")
             and search_page_has("post", "about/index.html")),
            ("word list skips common words and script or style text",
             "the" not in search_words and "and" not in search_words
             and "by" not in search_words
             and "scripttoken" not in search_words
             and "functionhidden" not in search_words
             and "styletoken" not in search_words),
            ("word list does not list its own file as a page",
             all(item.get("path") != search_module.INDEX_NAME
                 for item in search_pages)),
        ]
        for item in search_checks:
            name, ok = item[0], item[1]
            detail = item[2] if len(item) > 2 else ""
            if not check(name, ok, detail):
                failures.append(name)

        search_viewer = None
        search_viewer_port = 0
        viewer_page = b""
        viewer_js = ""
        viewer_js_type = ""
        served_index = {}
        served_index_type = ""
        viewer_type = ""
        try:
            search_viewer, search_viewer_port = start_viewer(str(search_site))
            search_base = "http://127.0.0.1:%d" % search_viewer_port
            with urllib.request.urlopen(search_base + "/searchable.html",
                                        timeout=10) as response:
                viewer_page = response.read()
                viewer_type = response.headers.get("Content-Type", "")
            with urllib.request.urlopen(
                    search_base + search_module.VIEWER_SCRIPT_PATH,
                    timeout=10) as response:
                viewer_js = response.read().decode("utf-8", "replace")
                viewer_js_type = response.headers.get("Content-Type", "")
            with urllib.request.urlopen(
                    search_base + search_module.VIEWER_INDEX_PATH,
                    timeout=10) as response:
                served_index = json.loads(response.read().decode("utf-8"))
                served_index_type = response.headers.get("Content-Type", "")
        finally:
            if search_viewer is not None:
                stop_viewer(search_viewer)
        viewer_checks = [
            ("viewer adds the search script to saved HTML pages",
             search_module.VIEWER_SNIPPET in viewer_page
             and viewer_page.count(search_module.VIEWER_SNIPPET) == 1
             and b"Quiet harbor notes" in viewer_page
             and "text/html" in viewer_type,
             viewer_page[-200:].decode("utf-8", "replace")),
            ("viewer strips CSP meta and keeps inline script text intact",
             b"Content-Security-Policy" not in viewer_page
             and b"var tricky = '</body>';" in viewer_page
             and viewer_page.count(search_module.VIEWER_SNIPPET) == 1
             and viewer_page.find(search_module.VIEWER_SNIPPET)
             < viewer_page.find(b"<script>var scripttoken")
             and viewer_page.find(search_module.VIEWER_SNIPPET)
             < viewer_page.rfind(b"</body>"),
             viewer_page[:300].decode("utf-8", "replace")),
            ("viewer serves the search script",
             "javascript" in viewer_js_type
             and "Search this saved site" in viewer_js
             and search_module.VIEWER_INDEX_PATH in viewer_js
             and "sitegrab-search-host" in viewer_js,
             viewer_js_type),
            ("viewer serves the word list as JSON",
             "application/json" in served_index_type
             and isinstance(served_index, dict)
             and served_index.get("pages") == search_pages
             and served_index.get("words") == search_words),
        ]
        for item in viewer_checks:
            name, ok = item[0], item[1]
            detail = item[2] if len(item) > 2 else ""
            if not check(name, ok, detail):
                failures.append(name)

        if not render_module.find_browser():
            print("  skip: Google Chrome was not found for the search box test.")
        else:
            ui_viewer = None
            ui_base = ""
            renderer = None
            ui_data = {}
            try:
                ui_viewer, ui_port = start_viewer(str(search_site))
                ui_base = "http://127.0.0.1:%d" % ui_port
                renderer = render_module.Renderer(timeout=30, idle=0.8)
                renderer.render(ui_base + "/searchable.html")
                session = renderer._session
                session.call("Fetch.disable")
                script = r"""(async () => {
                  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
                  for (let i = 0; i < 50; i++) {
                    if (document.getElementById("sitegrab-search-host")) { break; }
                    await wait(100);
                  }
                  const host = document.getElementById("sitegrab-search-host");
                  const root = host && host.shadowRoot;
                  if (!root) { return JSON.stringify({ error: "no-host" }); }
                  const q = root.getElementById("q");
                  const status = root.getElementById("status");
                  const results = root.getElementById("results");
                  async function run(text) {
                    q.value = text;
                    q.dispatchEvent(new Event("input", { bubbles: true }));
                    await wait(200);
                    for (let i = 0; i < 50; i++) {
                      const links = Array.from(results.querySelectorAll("a"));
                      if (!/^Searching/.test(status.textContent) &&
                          (links.length || /No pages match|No search word list|Type at least/.test(status.textContent))) {
                        return {
                          links: links.map((a) => a.getAttribute("href")),
                          status: status.textContent,
                          title: links.length ? links[0].querySelector(".title").textContent : ""
                        };
                      }
                      await wait(100);
                    }
                    return { links: [], status: status.textContent, timeout: true };
                  }
                  const first = await run("lantern");
                  const second = await run("lanterns zebra");
                  const third = await run("搜索");
                  return JSON.stringify({
                    placeholder: q.getAttribute("placeholder"),
                    first: first,
                    second: second,
                    third: third
                  });
                })()"""
                reply = session.call("Runtime.evaluate", {
                    "expression": script,
                    "awaitPromise": True,
                    "returnByValue": True,
                }, timeout=20)
                raw = (reply.get("result") or {}).get("value")
                if isinstance(raw, str):
                    try:
                        ui_data = json.loads(raw)
                    except ValueError:
                        ui_data = {}
            except Exception as exc:
                ui_data = {"error": str(exc)}
            finally:
                if renderer is not None:
                    renderer.close()
                if ui_viewer is not None:
                    stop_viewer(ui_viewer)
            first = ui_data.get("first") or {}
            second = ui_data.get("second") or {}
            third = ui_data.get("third") or {}
            if not check("viewer search box finds a page and shows no match",
                         ui_data.get("placeholder") == "Search this saved site"
                         and first.get("links") == ["/searchable.html"]
                         and first.get("title") == "Searchable Atlas"
                         and "1 page found" in first.get("status", "")
                         and second.get("links") == []
                         and "No pages match" in second.get("status", "")
                         and third.get("links") == ["/searchable.html"],
                         json.dumps(ui_data)[:500]):
                failures.append("viewer search box")

        no_search_site = tmp / "no-search-site"
        no_search_site.mkdir()
        (no_search_site / "index.html").write_text(
            "<html><body><h1>No word list</h1></body></html>", encoding="utf-8")
        (no_search_site / "fragment.html").write_text(
            "<p>No body tag</p>", encoding="utf-8")
        no_search_viewer = None
        no_page = b""
        fragment_page = b""
        range_status = 0
        range_header = ""
        range_body = b""
        no_index_reply = {}
        try:
            no_search_viewer, no_search_port = start_viewer(str(no_search_site))
            no_base = "http://127.0.0.1:%d" % no_search_port
            with urllib.request.urlopen(no_base + "/", timeout=10) as response:
                no_page = response.read()
            with urllib.request.urlopen(no_base + "/fragment.html", timeout=10) as response:
                fragment_page = response.read()
            range_request = urllib.request.Request(no_base + "/", headers={"Range": "bytes=0-19"})
            with urllib.request.urlopen(range_request, timeout=10) as response:
                range_status = response.status
                range_header = response.headers.get("Content-Range", "")
                range_body = response.read()
            with urllib.request.urlopen(
                    no_base + search_module.VIEWER_INDEX_PATH,
                    timeout=10) as response:
                no_index_reply = json.loads(response.read().decode("utf-8"))
        finally:
            if no_search_viewer is not None:
                stop_viewer(no_search_viewer)
        if not check("viewer adds the search box without a word list",
                     search_module.VIEWER_SNIPPET in no_page):
            failures.append("viewer search no index")
        if not check("viewer adds the search box to a page with no body tag",
                     search_module.VIEWER_SNIPPET in fragment_page
                     and fragment_page.rstrip().endswith(search_module.VIEWER_SNIPPET)
                     and b"No body tag" in fragment_page):
            failures.append("viewer search fragment")
        if not check("viewer HTML supports range requests",
                     range_status == 206
                     and range_header.startswith("bytes 0-19/")
                     and range_body == no_page[:20],
                     "%s %r %r" % (range_status, range_header, range_body)):
            failures.append("viewer search range")
        if not check("search endpoint reports a missing word list",
                     isinstance(no_index_reply, dict)
                     and no_index_reply.get("missing") is True
                     and no_index_reply.get("pages") == []):
            failures.append("search missing index")

        try:
            search_index_path.unlink()
        except OSError:
            pass
        rebuilt_result, _ = crawl(url + "searchable.html", search_root, 1,
                                  sitemap=False)
        try:
            rebuilt_index = json.loads(search_index_path.read_text("utf-8"))
        except (OSError, ValueError):
            rebuilt_index = {}
        rebuilt_words = rebuilt_index.get("words") if isinstance(rebuilt_index, dict) else {}
        rebuilt_pages = rebuilt_index.get("pages") if isinstance(rebuilt_index, dict) else []
        rebuilt_pos = {}
        for position, item in enumerate(rebuilt_pages if isinstance(rebuilt_pages, list) else []):
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                rebuilt_pos[item["path"]] = position
        rebuilt_hit = bool(isinstance(rebuilt_words, dict)
                           and "searchable.html" in rebuilt_pos
                           and rebuilt_pos["searchable.html"]
                           in (rebuilt_words.get("lanterns") or []))
        if not check("word list is rebuilt for a saved site that has none",
                     rebuilt_result.unchanged >= 1
                     and search_index_path.is_file()
                     and rebuilt_hit
                     and "about/index.html" in rebuilt_pos,
                     "unchanged=%s words=%s" % (
                         rebuilt_result.unchanged,
                         repr(rebuilt_words)[:200])):
            failures.append("search rebuild")

        server.search_variant = True
        try:
            updated_result, _ = crawl(url + "searchable.html", search_root, 1,
                                      overwrite=True, sitemap=False)
        finally:
            server.search_variant = False
        try:
            updated_index = json.loads(search_index_path.read_text("utf-8"))
        except (OSError, ValueError):
            updated_index = {}
        updated_words = updated_index.get("words") if isinstance(updated_index, dict) else {}
        updated_pages = updated_index.get("pages") if isinstance(updated_index, dict) else []
        updated_pos = {}
        for position, item in enumerate(updated_pages if isinstance(updated_pages, list) else []):
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                updated_pos[item["path"]] = position
        updated_title = ""
        if "searchable.html" in updated_pos:
            updated_title = updated_pages[updated_pos["searchable.html"]].get("title") or ""

        def updated_page_has(word, rel):
            ids = updated_words.get(word) if isinstance(updated_words, dict) else None
            return bool(isinstance(ids, list) and rel in updated_pos
                        and updated_pos[rel] in ids)

        if not check("word list updates when a saved page changes",
                     updated_result.errors == 0
                     and updated_title == "Updated Atlas"
                     and updated_page_has("comets", "searchable.html")
                     and not updated_page_has("harbor", "searchable.html")
                     and not updated_page_has("oranges", "searchable.html")
                     and "about/index.html" in updated_pos,
                     "title=%r words=%r" % (
                         updated_title,
                         list(updated_words)[:20] if isinstance(updated_words, dict) else "")):
            failures.append("search update")

        search_readme = (ROOT / "README.md").read_text("utf-8")
        if not check("README describes the saved-site search box and word list",
                     "Search inside a saved site" in search_readme
                     and ".sitegrab-search.json" in search_readme
                     and "search box" in search_readme):
            failures.append("search docs")

        cli_parser = build_parser()
        default_args = cli_parser.parse_args(["https://example.com"])
        ignore_args = cli_parser.parse_args(["https://example.com", "--ignore-robots"])
        alias_args = cli_parser.parse_args(["https://example.com", "--no-robots"])
        agent_args = cli_parser.parse_args(
            ["https://example.com", "--user-agent", "Test/1"])
        if not check("--ignore-robots is accepted",
                     ignore_args.ignore_robots and not default_args.ignore_robots):
            failures.append("CLI ignore flag")
        if not check("--no-robots stays an alias", alias_args.ignore_robots):
            failures.append("CLI robots alias")
        if not check("--user-agent is accepted", agent_args.user_agent == "Test/1"):
            failures.append("CLI user agent flag")
        scroll_args = cli_parser.parse_args(
            ["https://example.com", "--render-js", "--render-scroll"])
        if not check("--render-scroll is accepted with --render-js",
                     scroll_args.render_js and scroll_args.render_scroll
                     and not default_args.render_scroll):
            failures.append("CLI scroll flag")
        scroll_bad = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "sitegrab"),
             "https://example.com", "--render-scroll"],
            capture_output=True, text=True, timeout=30)
        if not check("--render-scroll needs --render-js",
                     scroll_bad.returncode == 2
                     and "--render-scroll" in scroll_bad.stderr,
                     (scroll_bad.stdout + scroll_bad.stderr).strip()[:200]):
            failures.append("CLI scroll without render")
        ignored_cli = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "sitegrab"),
             url + "secret/page.html", "--ignore-robots", "-d", "0",
             "-o", str(tmp / "cli-ignore")],
            capture_output=True, text=True, timeout=120)
        if not check("CLI --ignore-robots saves a blocked page",
                     ignored_cli.returncode == 0
                     and any((tmp / "cli-ignore").rglob("page.html")),
                     (ignored_cli.stdout + ignored_cli.stderr).strip()[:200]):
            failures.append("CLI ignore robots")
        server.seen_user_agents.clear()
        agent_cli = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "sitegrab"),
             url + "plain.html", "--user-agent", "SiteGrab-CLI/2", "-d", "0",
             "-o", str(tmp / "cli-agent")],
            capture_output=True, text=True, timeout=120)
        if not check("CLI --user-agent is sent",
                     agent_cli.returncode == 0
                     and "SiteGrab-CLI/2" in server.seen_user_agents,
                     ", ".join(sorted(server.seen_user_agents))[:160]):
            failures.append("CLI user agent run")
        version = subprocess.run([sys.executable, str(ROOT / "bin" / "sitegrab"), "--version"],
                                 capture_output=True, text=True, timeout=30)
        if not check("--version works", version.returncode == 0 and "SiteGrab" in version.stdout,
                     version.stdout.strip()):
            failures.append("CLI version")
        bad = subprocess.run([sys.executable, str(ROOT / "bin" / "sitegrab"), "not a url"],
                             capture_output=True, text=True, timeout=30)
        if not check("bad address is refused", bad.returncode == 2):
            failures.append("CLI bad url")
        blocked = subprocess.run(
            [sys.executable, str(ROOT / "bin" / "sitegrab"), url,
             "-d", "0", "-o", "/dev/null/sitegrab-test"],
            capture_output=True, text=True, timeout=60,
        )
        if not check("unwritable folder gives a clean error",
                     blocked.returncode == 1 and "Traceback" not in blocked.stderr
                     and "SiteGrab:" in blocked.stderr,
                     (blocked.stderr or "").strip()[:200]):
            failures.append("clean error")

        print("\nServer templates")
        server_site = tmp / "server-site"
        server_site.mkdir()
        (server_site / "index.html").write_text(
            "<!doctype html><h1>Static home</h1>\n", encoding="utf-8")
        (server_site / "about.html").write_text(
            "<!doctype html><h1>About</h1>\n", encoding="utf-8")
        (server_site / "server.py").write_text("print('template')\n",
                                              encoding="utf-8")

        def make_profile(**values):
            base = {
                "name": "Test server", "template": "files", "mode": "files",
                "folder": str(server_site), "port": "0", "start": "index.html",
                "spa": "no", "read_only": "no", "cookies": "",
                "target": "", "command": "", "file": "",
            }
            base.update(values)
            return servers_module.parse_values(base)

        parsed = servers_module.parse_profile(
            "# a note\n\nname = My files\nmode = files\nfolder = %s\n"
            "port = 0\nstart = index.html\nspa = no\nread_only = yes\n"
            "template = files\ncookies =\ntarget =\ncommand =\n" % server_site)
        if not check("server text parser reads comments, spaces and empty lines",
                     not parsed["errors"] and parsed["name"] == "My files"
                     and parsed["read_only"] is True
                     and parsed["start"] == "index.html",
                     parsed["error"]):
            failures.append("server parser")
        broken = servers_module.parse_profile(
            "name = Bad\nmode = files\nfolder = %s\nport = 70000\n"
            "spa = maybe\nwat = 1\nstart = index.html\n" % server_site)
        if not check("server text parser reports bad keys and values",
                     any("known field" in item for item in broken["errors"])
                     and any("Port" in item for item in broken["errors"])
                     and any("yes or no" in item for item in broken["errors"]),
                     "; ".join(broken["errors"])):
            failures.append("server parser errors")
        twice = servers_module.parse_profile(
            "name = A\nname = B\nmode = files\nfolder = %s\nstart = index.html\n"
            % server_site)
        if not check("server text parser rejects a field twice",
                     any("twice" in item for item in twice["errors"]),
                     "; ".join(twice["errors"])):
            failures.append("server parser duplicate")

        cookie_file = tmp / "server-cookies.json"
        cookie_file.write_text(json.dumps({"cookies": [{
            "name": "sid", "value": "abc", "domain": "127.0.0.1",
            "path": "/", "secure": False,
        }]}), encoding="utf-8")
        template_problems = []
        for template in servers_module.template_examples():
            values = dict(template["fields"])
            values.update({
                "folder": str(server_site),
                "start": ("index.html" if template["mode"] in ("files", "relay")
                          else "server.py" if template["id"] == "code" else ""),
                "cookies": "", "target": "", "command": "", "port": "0",
            })
            if template["mode"] == "open":
                values.update({"folder": "", "start": "",
                               "target": "https://example.com"})
            elif template["mode"] == "command":
                values.update({"start": "",
                               "command": "%s -m http.server {port}" % sys.executable})
            elif template["id"] == "relay-auth":
                values["cookies"] = str(cookie_file)
            profile = servers_module.parse_values(values)
            if profile["errors"]:
                template_problems.append(template["id"] + ": " + profile["error"])
        if not check("every template has a valid local example",
                     not template_problems, "; ".join(template_problems)[:400]):
            failures.append("template examples")
        template_map = {item["id"]: item
                        for item in servers_module.template_examples()}
        if not check("template picker reads the plain text template files",
                     template_map["media"]["fields"]["start"] == "video.mp4"
                     and template_map["game-server"]["fields"]["port"] == "27015"
                     and template_map["game-server"]["fields"]["command"]
                     == "./start-server.sh {port}"
                     and template_map["files"]["fields"]["folder"] == ""
                     and template_map["code"]["fields"]["start"] == "server.py"
                     and "later" not in template_map["code"]["description"].lower()
                     and "name = Files" in template_map["files"]["text"]):
            failures.append("template file values")

        live_cookie_profile = servers_module.parse_profile(
            "name = Live cookies\ntemplate = live-only\nmode = open\n"
            "target = https://example.com/\ncookies = %s\n" % cookie_file)
        if not check("Live site only profile keeps a cookies file",
                     not live_cookie_profile["errors"]
                     and live_cookie_profile["cookies"] == str(cookie_file),
                     live_cookie_profile["error"]):
            failures.append("live-only cookies profile")
        readonly_source = (
            '<!doctype html><html><head><meta charset="utf-8"><title>Receipt</title>'
            '<meta http-equiv="refresh" content="0;url=/live">'
            '<link rel="modulepreload" href="/app.js">'
            '<link rel="prefetch" href="/next-page.html">'
            '<script src="/app.js"></script></head>'
            '<body onload="go()"><a id="l" href="https://example.com/live" '
            'target="_blank">Live link</a>'
            '<form id="f" action="/pay" method="post">'
            '<input id="i" name="card" value="4242">'
            '<button id="b" type="submit" onclick="send()">Pay</button></form>'
            '<iframe id="fr" src="https://example.com/frame"></iframe>'
            '<p id="out">Receipt body and &amp; text</p>'
            '<script>document.write("bad")</script></body></html>')
        readonly_html = rewrite.make_readonly_html(
            readonly_source, "https://example.com/receipt", "2026-12-17 10:00")

        def readonly_tag(tag, attr_id):
            match = re.search(r"<%s\b[^>]*\bid=\"%s\"[^>]*>" % (tag, attr_id),
                              readonly_html, re.I)
            return match.group(0) if match else ""

        ro_anchor = readonly_tag("a", "l")
        ro_form = readonly_tag("form", "f")
        ro_input = readonly_tag("input", "i")
        ro_button = readonly_tag("button", "b")
        ro_iframe = readonly_tag("iframe", "fr")
        ro_checks = [
            ("read-only HTML removes scripts and reloads",
             "<script" not in readonly_html.lower()
             and "document.write" not in readonly_html
             and "app.js" not in readonly_html
             and "next-page.html" not in readonly_html
             and "modulepreload" not in readonly_html.lower()
             and "prefetch" not in readonly_html.lower()
             and "http-equiv" not in readonly_html.lower()),
            ("read-only HTML keeps the readable text",
             "Receipt body and &amp; text" in readonly_html),
            ("read-only HTML marks itself and shows a banner",
             "data-sitegrab-readonly=\"true\"" in readonly_html
             and "<meta name=\"sitegrab-readonly\" content=\"true\">" in readonly_html
             and 'id="sitegrab-readonly-banner"' in readonly_html
             and "Read-only copy. Links and forms do not work." in readonly_html),
            ("read-only HTML makes links inert",
             bool(ro_anchor) and "href" not in ro_anchor.lower()
             and "example.com/live" not in readonly_html,
             ro_anchor),
            ("read-only HTML makes forms inert",
             bool(ro_form) and "inert" in ro_form.lower()
             and "action" not in ro_form.lower()
             and "method" not in ro_form.lower()
             and "readonly" in ro_input.lower()
             and "disabled" in ro_button.lower()
             and "onclick" not in readonly_html.lower(),
             ro_form + " " + ro_button),
            ("read-only HTML removes refresh, frames and handlers",
             "http-equiv" not in readonly_html.lower()
             and "onload" not in readonly_html.lower()
             and bool(ro_iframe) and "src" not in ro_iframe.lower(),
             ro_iframe),
        ]
        for name, ok, *detail in ro_checks:
            if not check(name, ok, detail[0] if detail else ""):
                failures.append(name)

        readonly_site = tmp / "server-readonly-copy"
        readonly_site.mkdir()
        (readonly_site / "index.html").write_text(readonly_html, encoding="utf-8")
        (readonly_site / ".sitegrab").write_text(json.dumps({
            "url": "https://example.com/receipt", "start": "index.html",
            "read_only": True,
        }), encoding="utf-8")
        ro_recommend = servers_module.recommend(str(readonly_site))
        if not check("type check finds a read-only copy",
                     ro_recommend["template"] == "files"
                     and ro_recommend.get("read_only") is True
                     and ro_recommend.get("needs_live") is False
                     and "read-only copy" in ro_recommend["reason"].lower(),
                     repr(ro_recommend)[:240]):
            failures.append("type check read-only copy")
        ro_server, ro_port = start_viewer(str(readonly_site))
        try:
            with urllib.request.urlopen(
                    "http://127.0.0.1:%d/" % ro_port, timeout=10) as reply:
                ro_served = reply.read().decode("utf-8", "replace")
            post_request = urllib.request.Request(
                "http://127.0.0.1:%d/pay" % ro_port, data=b"card=1", method="POST")
            with urllib.request.urlopen(post_request, timeout=10) as reply:
                ro_posted = reply.read().decode("utf-8", "replace")
        finally:
            stop_viewer(ro_server)
        if not check("a read-only copy is served read-only",
                     "Read-only copy" in ro_served
                     and "This form was not sent." in ro_posted,
                     ro_posted[:160]):
            failures.append("read-only copy serving")

        files_check = servers_module.recommend(str(server_site))
        if not check("type check picks Files for a start page",
                     files_check["template"] == "files"
                     and files_check.get("needs_live") is False
                     and files_check.get("message") == ""):
            failures.append("type check files")
        saved_static = tmp / "server-saved-static"
        saved_static.mkdir()
        (saved_static / "index.html").write_text("<h1>Saved</h1>\n", encoding="utf-8")
        (saved_static / ".sitegrab").write_text(json.dumps({
            "url": "http://127.0.0.1:1/", "start": "index.html",
        }), encoding="utf-8")
        if not check("type check picks Files for a complete saved site",
                     servers_module.recommend(str(saved_static))["template"] == "files"):
            failures.append("type check saved files")
        relay_site = tmp / "server-relay-site"
        relay_site.mkdir()
        (relay_site / "index.html").write_text("<h1>Relay</h1>\n", encoding="utf-8")
        (relay_site / ".sitegrab").write_text(json.dumps({
            "url": "http://127.0.0.1:1/", "start": "index.html",
        }), encoding="utf-8")
        (relay_site / "manifest.json").write_text(json.dumps({"entries": {
            "http://127.0.0.1:1/api/data": {"status": "failed"},
        }}), encoding="utf-8")
        if not check("type check picks Live relay for missing saved files",
                     servers_module.recommend(str(relay_site))["template"] == "relay"):
            failures.append("type check relay")
        ws_site = tmp / "server-ws"
        ws_site.mkdir()
        (ws_site / "index.html").write_text(
            "<script>new WebSocket('wss://example.org/socket')</script>\n",
            encoding="utf-8")
        ws_check = servers_module.recommend(str(ws_site))
        if not check("type check picks Live site only for a WebSocket",
                     ws_check["template"] == "live-only"):
            failures.append("type check websocket")
        if not check("folder check calls itself a hint and names live requests",
                     ws_check.get("hint") == servers_module.CHECK_HINT
                     and any("WebSocket connection to wss://example.org/socket" in item
                             for item in ws_check.get("live_requests") or []),
                     repr(ws_check.get("live_requests"))[:240]):
            failures.append("folder check hint")
        comment_site = tmp / "server-comment"
        comment_site.mkdir()
        (comment_site / "index.html").write_text(
            '<script>// fetch("/comment-only.png") is only a comment.\n</script>\n',
            encoding="utf-8")
        comment_check = servers_module.recommend(str(comment_site))
        if not check("folder check ignores requests in comments",
                     not any("comment-only" in item
                             for item in comment_check.get("live_requests") or []),
                     repr(comment_check.get("live_requests"))[:240]):
            failures.append("folder check comments")
        literal_site = tmp / "server-literal"
        (literal_site / "api").mkdir(parents=True)
        (literal_site / "api" / "stocks.html").write_text("{}", encoding="utf-8")
        (literal_site / "index.html").write_text(
            '<script>fetch("/api/stocks")</script>\n', encoding="utf-8")
        (literal_site / ".sitegrab").write_text(json.dumps({
            "url": "https://example.com/", "start": "index.html",
        }), encoding="utf-8")
        literal_check = servers_module.recommend(str(literal_site))
        if not check("folder check does not call a literal saved request run time built",
                     not any("built at run time" in item
                             for item in literal_check.get("live_requests") or [])
                     and literal_check["template"] == "relay",
                     repr(literal_check.get("live_requests"))[:240]):
            failures.append("folder check literal")
        dup_site = tmp / "server-dup"
        dup_site.mkdir()
        for dup_name in ("index.html", "other.html"):
            (dup_site / dup_name).write_text(
                '<script>fetch("https://api.example.org/data")</script>\n',
                encoding="utf-8")
        dup_requests = servers_module.recommend(str(dup_site)).get("live_requests") or []
        if not check("folder check lists one hint for the same request",
                     len([item for item in dup_requests
                          if "api.example.org/data" in item]) == 1,
                     repr(dup_requests)[:240]):
            failures.append("folder check duplicate hint")
        xhr_site = tmp / "server-xhr"
        xhr_site.mkdir()
        (xhr_site / "app.js").write_text(
            'var x = new XMLHttpRequest(); x.open("POST", "/run");\n',
            encoding="utf-8")
        (xhr_site / "index.html").write_text(
            '<script src="app.js"></script>\n', encoding="utf-8")
        xhr_hints = servers_module.recommend(str(xhr_site)).get("live_requests") or []
        if not check("folder check does not list one POST request twice",
                     any("XHR POST request: /run" in item for item in xhr_hints)
                     and not any("script POST request" in item for item in xhr_hints),
                     repr(xhr_hints)[:240]):
            failures.append("folder check POST duplicate")
        if not check("live check says in plain words that a live server is needed",
                     ws_check.get("needs_live") is True
                     and ws_check.get("message") == servers_module.NEEDS_LIVE
                     and servers_module.NEEDS_LIVE
                     == "This site needs a live server, a copy will not work."
                     and (ws_check.get("reason") or "").startswith(
                         servers_module.NEEDS_LIVE)):
            failures.append("live check wording")
        if not check("live check gives no start file or target without a saved site",
                     ws_check.get("start") == ""
                     and ws_check.get("target") == ""):
            failures.append("live check fields")
        ws_saved = tmp / "server-ws-saved"
        ws_saved.mkdir()
        (ws_saved / "index.html").write_text(
            "<script>new WebSocket('wss://example.org/socket')</script>\n",
            encoding="utf-8")
        (ws_saved / ".sitegrab").write_text(json.dumps({
            "url": "https://real.example.org/app/", "start": "index.html",
        }), encoding="utf-8")
        ws_saved_check = servers_module.recommend(str(ws_saved))
        if not check("live check uses the saved site address as the live target",
                     ws_saved_check["template"] == "live-only"
                     and ws_saved_check.get("start") == ""
                     and ws_saved_check.get("target")
                     == "https://real.example.org/app/"):
            failures.append("live check target")
        post_site = tmp / "server-post"
        post_site.mkdir()
        (post_site / "index.html").write_text(
            "<script>fetch('/api/save', {method: 'POST'})</script>\n",
            encoding="utf-8")
        if not check("type check picks Live site only for a script POST",
                     servers_module.recommend(str(post_site))["template"] == "live-only"):
            failures.append("type check post")
        form_site = tmp / "server-form"
        form_site.mkdir()
        (form_site / "index.html").write_text(
            '<form method="post" action="/save"><input name="x"></form>\n',
            encoding="utf-8")
        if not check("type check picks Read-only forms for a form",
                     servers_module.recommend(str(form_site))["template"] == "forms"):
            failures.append("type check form")
        login_site = tmp / "server-login"
        login_site.mkdir()
        (login_site / "index.html").write_text(
            '<form method="post" action="/login"><input type="password"></form>\n',
            encoding="utf-8")
        (login_site / ".sitegrab").write_text(json.dumps({
            "url": "https://example.com/", "start": "index.html",
        }), encoding="utf-8")
        (login_site / "manifest.json").write_text(json.dumps({"entries": {
            "https://example.com/private": {"status": "failed"},
        }}), encoding="utf-8")
        if not check("type check picks Relay + sign-in for a login page",
                     servers_module.recommend(str(login_site))["template"] == "relay-auth"):
            failures.append("type check login")
        login_plain = tmp / "server-login-plain"
        login_plain.mkdir()
        (login_plain / "index.html").write_text(
            '<form method="post" action="/signin"><input type="password"></form>\n',
            encoding="utf-8")
        login_plain_check = servers_module.recommend(str(login_plain))
        if not check("type check picks Live site only for a sign-in without saved files",
                     login_plain_check["template"] == "live-only"
                     and login_plain_check.get("needs_live") is True
                     and login_plain_check.get("start") == ""
                     and servers_module.NEEDS_LIVE in login_plain_check.get("reason", "")):
            failures.append("type check plain login")
        login_saved = tmp / "server-login-saved"
        login_saved.mkdir()
        (login_saved / "index.html").write_text(
            '<form method="post" action="/signin"><input type="password"></form>\n',
            encoding="utf-8")
        (login_saved / ".sitegrab").write_text(json.dumps({
            "url": "https://example.com/", "start": "index.html",
        }), encoding="utf-8")
        login_saved_check = servers_module.recommend(str(login_saved))
        if not check("type check picks Relay + sign-in for a saved sign-in page",
                     login_saved_check["template"] == "relay-auth"
                     and login_saved_check.get("needs_live") is False):
            failures.append("type check saved login")
        other_site = tmp / "server-other"
        other_site.mkdir()
        (other_site / "index.html").write_text(
            '<script>fetch("https://api.example.org/data")</script>\n',
            encoding="utf-8")
        if not check("type check picks Live site only for another host",
                     servers_module.recommend(str(other_site))["template"] == "live-only"):
            failures.append("type check other host")
        unknown_site = tmp / "server-unknown"
        unknown_site.mkdir()
        (unknown_site / "notes.txt").write_text("nothing to serve\n", encoding="utf-8")
        if not check("type check cannot tell an unknown folder",
                     servers_module.recommend(str(unknown_site))["template"] == "live-only"):
            failures.append("type check unknown")
        game_site = tmp / "server-game"
        game_site.mkdir()
        (game_site / "index.html").write_text("<h1>Game</h1>\n", encoding="utf-8")
        (game_site / "game.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")
        if not check("type check picks Game files for a game folder",
                     servers_module.recommend(str(game_site))["template"] == "game"):
            failures.append("type check game")
        media_site = tmp / "server-media"
        media_site.mkdir()
        (media_site / "clip.mp4").write_bytes(b"test video")
        if not check("type check picks Media files for a media folder",
                     servers_module.recommend(str(media_site))["template"] == "media"):
            failures.append("type check media")
        spa_site = tmp / "server-spa"
        spa_site.mkdir()
        (spa_site / "index.html").write_text(
            '<div id="root"></div><script src="app.js"></script>\n', encoding="utf-8")
        (spa_site / "app.js").write_text("console.log('spa')\n", encoding="utf-8")
        if not check("type check picks a single-page app",
                     servers_module.recommend(str(spa_site))["template"] == "spa"):
            failures.append("type check spa")

        files_profile = make_profile(name="Files test")
        if not check("Files profile is valid", not files_profile["errors"],
                     files_profile["error"]):
            failures.append("files profile")
        files_entry = servers_module.start_profile(files_profile)
        try:
            with urllib.request.urlopen(files_entry["url"], timeout=10) as response:
                files_body = response.read()
            if not check("Files template serves the start page",
                         b"Static home" in files_body, files_body[:120]):
                failures.append("files template")
        finally:
            servers_module.stop_running(files_entry)

        spa_profile = make_profile(name="SPA test", template="spa", spa="yes")
        spa_entry = servers_module.start_profile(spa_profile)
        spa_base = "http://127.0.0.1:%d/" % spa_entry["port"]
        try:
            request = urllib.request.Request(spa_base + "deep/clean",
                                             headers={"Accept": "text/html"})
            with urllib.request.urlopen(request, timeout=30) as response:
                spa_body = response.read()
            if not check("SPA fallback serves the start file",
                         b"Static home" in spa_body, spa_body[:120]):
                failures.append("spa fallback")
            request = urllib.request.Request(spa_base + "missing.json",
                                             headers={"Accept": "application/json"})
            try:
                urllib.request.urlopen(request, timeout=10)
                spa_code = 200
            except urllib.error.HTTPError as exc:
                spa_code = exc.code
            if not check("SPA fallback leaves a data request missing", spa_code == 404,
                         str(spa_code)):
                failures.append("spa fallback data")
        finally:
            servers_module.stop_running(spa_entry)

        forms_profile = make_profile(name="Forms test", template="forms", read_only="yes")
        forms_entry = servers_module.start_profile(forms_profile)
        try:
            request = urllib.request.Request(
                "http://127.0.0.1:%d/save" % forms_entry["port"],
                data=b"x=1",
                headers={"Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(request, timeout=30) as response:
                form_body = response.read()
            if not check("read-only form shows a local not-sent reply",
                         b"not sent" in form_body.lower(), form_body[:160]):
                failures.append("read-only form")
        finally:
            servers_module.stop_running(forms_entry)

        live_seen = []
        class LiveServer(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                live_seen.append(self.headers.get("Cookie"))
                body = b'{"live": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        live_server = ThreadingHTTPServer(("127.0.0.1", 0), LiveServer)
        live_server.daemon_threads = True
        threading.Thread(target=live_server.serve_forever, daemon=True).start()
        live_origin = "http://127.0.0.1:%d" % live_server.server_address[1]
        try:
            (relay_site / ".sitegrab").write_text(json.dumps({
                "url": live_origin + "/", "start": "index.html",
            }), encoding="utf-8")
            relay_profile = make_profile(name="Relay test", mode="relay",
                                         folder=str(relay_site),
                                         template="relay-auth",
                                         cookies=str(cookie_file))
            relay_entry = servers_module.start_profile(relay_profile)
            try:
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/live.json" % relay_entry["port"],
                        timeout=10) as response:
                    relay_body = response.read()
                if not check("relay fills a missing file",
                             b'"live": true' in relay_body, relay_body[:120]):
                    failures.append("relay fill")
                if not check("relay sends the cookies file to the saved site",
                             live_seen and live_seen[-1] == "sid=abc",
                             repr(live_seen[-1] if live_seen else None)):
                    failures.append("relay cookie")
                if not check("relay keeps the live reply",
                             (relay_site / "live.json").is_file()):
                    failures.append("relay cache")
            finally:
                servers_module.stop_running(relay_entry)

            relay_spa = make_profile(name="Relay SPA test", mode="relay",
                                     folder=str(relay_site),
                                     template="relay-spa", spa="yes")
            relay_spa_entry = servers_module.start_profile(relay_spa)
            try:
                request = urllib.request.Request(
                    "http://127.0.0.1:%d/clean/route" % relay_spa_entry["port"],
                    headers={"Accept": "text/html"})
                with urllib.request.urlopen(request, timeout=30) as response:
                    relay_spa_body = response.read()
                if not check("relay + clean URLs serves the start file",
                             b"<h1>Relay</h1>" in relay_spa_body,
                             relay_spa_body[:120]):
                    failures.append("relay spa")
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/fresh.json" % relay_spa_entry["port"],
                        timeout=10) as response:
                    fresh_body = response.read()
                if not check("relay + clean URLs still fills a missing file",
                             b'"live": true' in fresh_body, fresh_body[:120]):
                    failures.append("relay spa fill")
            finally:
                servers_module.stop_running(relay_spa_entry)
        finally:
            live_server.shutdown()
            live_server.server_close()

        cookie = [{"name": "sid", "value": "abc", "domain": "127.0.0.1",
                   "path": "/"}]
        if not check("cookie is sent to its own host",
                     serve_module._cookie_header(cookie, "http://127.0.0.1/x")
                     == "sid=abc"):
            failures.append("cookie own host")
        if not check("cookie is not sent to another host",
                     serve_module._cookie_header(cookie, "http://example.org/")
                     == ""):
            failures.append("cookie other host")
        if not check("secure cookie is not sent over http",
                     serve_module._cookie_header(
                         [dict(cookie[0], secure=True)], "http://127.0.0.1/x") == ""):
            failures.append("cookie secure")

        command_site = tmp / "server-command"
        command_site.mkdir()
        (command_site / "index.html").write_text("<h1>Command home</h1>\n",
                                                 encoding="utf-8")
        profile_manager = servers_module.ServerManager(str(tmp / "server-profiles"))
        saved_command = profile_manager.save({
            "name": "Game server test", "template": "game-server",
            "mode": "command", "folder": str(command_site), "port": "0",
            "start": "", "spa": "no", "read_only": "no", "cookies": "",
            "target": "", "file": "",
            "command": "%s -u -m http.server {port} --bind 127.0.0.1" % sys.executable,
        })
        if not check("server profile is saved as plain text",
                     saved_command["file"].endswith(".server")
                     and "name = Game server test" in (
                         tmp / "server-profiles" / saved_command["file"]).read_text("utf-8")
                     and "{port}" in (
                         tmp / "server-profiles" / saved_command["file"]).read_text("utf-8")):
            failures.append("server profile text")
        if not check("no server starts by itself", profile_manager.running == {}):
            failures.append("server auto start")
        started_command = profile_manager.start(saved_command["file"])
        try:
            if not check("game server starts and shows its port",
                         started_command.get("running")
                         and int(started_command.get("port") or 0) > 0
                         and str(started_command.get("url") or "").startswith(
                             "http://127.0.0.1:"),
                         repr(started_command.get("url"))):
                failures.append("game server start")
            with urllib.request.urlopen(started_command["url"] + "index.html",
                                        timeout=10) as response:
                command_body = response.read()
            if not check("game server serves from its folder",
                         b"Command home" in command_body, command_body[:120]):
                failures.append("game server page")
        finally:
            profile_manager.stop(saved_command["file"])
        if not check("game server stops", profile_manager.running == {}):
            failures.append("game server stop")
        stopped_command = next(
            (item for item in profile_manager.status().get("servers") or []
             if item.get("file") == saved_command["file"]), {})
        if not check("stopped command server keeps its log",
                     stopped_command.get("status") == "Stopped"
                     and "Serving HTTP" in str(stopped_command.get("log") or ""),
                     repr(stopped_command.get("log"))[:200]):
            failures.append("stopped command log")
        profile_manager.delete(saved_command["file"])

        warn_manager = servers_module.ServerManager(str(tmp / "warn-profiles"))
        warn_saved = warn_manager.save({
            "name": "Warn test", "template": "files", "mode": "files",
            "folder": str(ws_saved), "port": "0", "start": "index.html",
            "spa": "no", "read_only": "no", "cookies": "", "target": "",
            "command": "",
        })
        warn_started = warn_manager.start(warn_saved["file"])
        try:
            if not check("start check warns when the folder needs a live server",
                         warn_started.get("warning") == servers_module.NEEDS_LIVE,
                         repr(warn_started.get("warning"))):
                failures.append("start live warning")
        finally:
            warn_manager.stop(warn_saved["file"])
        warn_manager.delete(warn_saved["file"])

        print("\nCustom code")
        code_pick = tmp / "code-pick"
        code_pick.mkdir()
        (code_pick / "run.py").write_text("print('pick')\n", encoding="utf-8")
        code_rec = servers_module.recommend(str(code_pick))
        if not check("type check picks Custom code for a Python folder",
                     code_rec["template"] == "code"
                     and code_rec["likely"] == "code"
                     and code_rec["start"] == "run.py"
                     and not code_rec["needs_live"]
                     and code_rec["target"] == "",
                     repr(code_rec)):
            failures.append("code recommend")
        code_mixed = tmp / "code-mixed"
        code_mixed.mkdir()
        (code_mixed / "index.html").write_text(
            "<!doctype html><h1>Mixed</h1>\n", encoding="utf-8")
        (code_mixed / "server.py").write_text("print('mixed')\n", encoding="utf-8")
        mixed_rec = servers_module.recommend(str(code_mixed))
        if not check("type check still picks Files when a page is present",
                     mixed_rec["template"] == "files", repr(mixed_rec)):
            failures.append("code mixed recommend")
        mixed_pref = servers_module.recommend(str(code_mixed), preferred="code")
        if not check("type check keeps Custom code for a page folder when chosen",
                     mixed_pref["template"] == "code"
                     and mixed_pref["start"] == "server.py"
                     and not mixed_pref["needs_live"], repr(mixed_pref)):
            failures.append("code preferred recommend")
        code_bad = tmp / "code-bad"
        code_bad.mkdir()
        (code_bad / "server.py").write_text("", encoding="utf-8")
        bad_rec = servers_module.recommend(str(code_bad))
        code_big = tmp / "code-big"
        code_big.mkdir()
        (code_big / "app.py").write_text("x = 1\n" * 20000, encoding="utf-8")
        big_rec = servers_module.recommend(str(code_big))
        code_link = tmp / "code-link"
        code_link.mkdir()
        outside_script = tmp / "outside-script.py"
        outside_script.write_text("print('out')\n", encoding="utf-8")
        code_link_ok = True
        try:
            (code_link / "server.py").symlink_to(outside_script)
        except OSError:
            code_link_ok = False
        link_rec = (servers_module.recommend(str(code_link))
                    if code_link_ok else {"template": "live-only"})
        if not check("type check ignores Python files that Custom code cannot run",
                     bad_rec["template"] != "code"
                     and big_rec["template"] != "code"
                     and link_rec["template"] != "code",
                     "%s / %s / %s" % (bad_rec["template"], big_rec["template"],
                                      link_rec["template"])):
            failures.append("code bad python recommend")
        code_site = tmp / "code-site"
        code_site.mkdir()
        (code_site / "hello.txt").write_text("hello from folder\n",
                                              encoding="utf-8")
        (code_site / "notes.txt").write_text("not python\n", encoding="utf-8")
        (code_site / "empty.py").write_text("", encoding="utf-8")
        (code_site / "binary.py").write_bytes(b"\x00\x01\x02")
        (code_site / "big.py").write_text("x = 1\n" * 20000, encoding="utf-8")
        outside_file = tmp / "code-secret.txt"
        outside_file.write_text("top secret\n", encoding="utf-8")
        link_path = code_site / "link.py"
        try:
            link_path.symlink_to(outside_file)
        except OSError:
            link_path = None
        outside_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        outside_socket.bind(("127.0.0.1", 0))
        outside_socket.listen(5)
        outside_port = outside_socket.getsockname()[1]
        (code_site / "probe.json").write_text(json.dumps({
            "secret": str(outside_file), "outside": outside_port,
        }), encoding="utf-8")
        code_server_source = '''import json
import os
import socket
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1])
FOLDER = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(FOLDER, "probe.json"), encoding="utf-8") as handle:
    CONFIG = json.load(handle)


def probe():
    out = {
        "argv": sys.argv[1:],
        "cwd": os.getcwd(),
        "folder": FOLDER,
        "name": __name__,
        "file": globals().get("__file__"),
        "env_port": os.environ.get("PORT"),
        "env_env_port": os.environ.get("SITEGRAB_PORT"),
        "env_folder": os.environ.get("SITEGRAB_FOLDER"),
        "env_tmp": os.environ.get("TMPDIR"),
    }
    try:
        with open(os.path.join(FOLDER, "hello.txt"), encoding="utf-8") as handle:
            out["read_own"] = handle.read().strip()
    except Exception as exc:
        out["read_own"] = "ERR " + type(exc).__name__
    try:
        with open(os.path.join(FOLDER, "made.txt"), "w", encoding="utf-8") as handle:
            handle.write("x")
        out["write_own"] = "allowed"
    except Exception as exc:
        out["write_own"] = "blocked " + type(exc).__name__
    out["temp_path"] = ""
    try:
        own_temp = tempfile.mkdtemp(prefix="probe-")
        own_temp_file = os.path.join(own_temp, "made.txt")
        with open(own_temp_file, "w", encoding="utf-8") as handle:
            handle.write("temp ok")
        own_locked = os.path.join(own_temp, "locked")
        os.mkdir(own_locked)
        with open(os.path.join(own_locked, "inside.txt"), "w", encoding="utf-8") as handle:
            handle.write("locked")
        os.chmod(own_locked, 0)
        out["temp_write"] = "allowed"
        out["temp_path"] = own_temp_file
    except Exception as exc:
        out["temp_write"] = "blocked " + type(exc).__name__
    try:
        with open(CONFIG["secret"], encoding="utf-8") as handle:
            out["read_outside"] = handle.read()[:5]
    except Exception as exc:
        out["read_outside"] = "blocked " + type(exc).__name__
    try:
        sock = socket.create_connection(("127.0.0.1", int(CONFIG["outside"])), timeout=1)
        sock.close()
        out["outbound"] = "allowed"
    except Exception as exc:
        out["outbound"] = "blocked " + type(exc).__name__
    try:
        done = subprocess.run(["/bin/echo", "hi"], capture_output=True, timeout=2)
        out["exec"] = "allowed " + done.stdout.decode().strip()
    except Exception as exc:
        out["exec"] = "blocked " + type(exc).__name__
    try:
        with open("/tmp/sitegrab-outside-write.txt", "w", encoding="utf-8") as handle:
            handle.write("x")
        out["write_outside_tmp"] = "allowed"
    except Exception as exc:
        out["write_outside_tmp"] = "blocked " + type(exc).__name__
    return out


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        body = json.dumps(probe()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


print("code log line", flush=True)
ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
'''
        (code_site / "server.py").write_text(code_server_source,
                                             encoding="utf-8")

        def code_profile(**values):
            base = {
                "name": "Code test", "template": "code", "mode": "code",
                "folder": str(code_site), "port": "0", "start": "server.py",
                "spa": "no", "read_only": "no", "cookies": "",
                "target": "", "command": "", "file": "",
            }
            base.update(values)
            return servers_module.parse_values(base)

        code_valid = code_profile()
        if not check("valid Custom code profile passes the check",
                     not code_valid["errors"], code_valid["error"]):
            failures.append("code profile valid")
        code_bad_cases = [
            ("custom code needs a Python file",
             code_profile(start=""), "needs a Python file"),
            ("custom code file must be .py",
             code_profile(start="notes.txt"), "must end in .py"),
            ("custom code file stays in the folder",
             code_profile(start="../server.py"), "inside the folder"),
            ("custom code file must exist",
             code_profile(start="missing.py"), "not in the folder"),
            ("custom code file cannot be empty",
             code_profile(start="empty.py"), "empty"),
            ("custom code file must be text",
             code_profile(start="binary.py"), "plain UTF-8"),
            ("custom code file has a size limit",
             code_profile(start="big.py"), "KB or smaller"),
        ]
        if link_path is not None:
            code_bad_cases.append((
                "custom code symlink cannot leave the folder",
                code_profile(start="link.py"), "inside the folder"))
        for label, item, expected in code_bad_cases:
            if not check(label,
                         any(expected in part for part in item.get("errors") or []),
                         item.get("error") or ""):
                failures.append(label)

        starter_folder = tmp / "code-starter"
        starter_folder.mkdir()
        (starter_folder / "index.html").write_text(
            "<!doctype html><h1>Starter home</h1>\n", encoding="utf-8")
        (starter_folder / "data.txt").write_text("from folder\n", encoding="utf-8")
        starter_path, starter_created = code_runner_module.write_starter_server(
            str(starter_folder))
        starter_rel, starter_problem = code_runner_module.check_script(
            str(starter_folder), "server.py")
        starter_text = ""
        try:
            starter_text = (starter_folder / "server.py").read_text(encoding="utf-8")
        except OSError:
            pass
        if not check("Custom code starter writes a working server.py",
                     starter_created is True
                     and os.path.realpath(starter_path)
                     == os.path.realpath(str(starter_folder / "server.py"))
                     and starter_rel == "server.py" and not starter_problem
                     and "SimpleHTTPRequestHandler" in starter_text
                     and starter_text == code_runner_module.starter_server_text()):
            failures.append("code starter write")
        (starter_folder / "server.py").write_text(
            "# my own server\n", encoding="utf-8")
        _starter_again_path, starter_again_created = code_runner_module.write_starter_server(
            str(starter_folder))
        if not check("Custom code starter keeps an existing server.py",
                     starter_again_created is False
                     and (starter_folder / "server.py").read_text(encoding="utf-8")
                     == "# my own server\n"):
            failures.append("code starter existing")
        try:
            code_runner_module.write_starter_server(str(tmp / "no-such-starter"))
            starter_error = ""
        except ValueError as exc:
            starter_error = str(exc)
        if not check("Custom code starter needs a folder that is there",
                     "not there" in starter_error, starter_error):
            failures.append("code starter missing folder")
        starter_run_folder = tmp / "code-starter-run"
        starter_run_folder.mkdir()
        (starter_run_folder / "index.html").write_text(
            "<!doctype html><h1>Starter home</h1>\n", encoding="utf-8")
        (starter_run_folder / "data.txt").write_text("from folder\n",
                                                      encoding="utf-8")
        code_runner_module.write_starter_server(str(starter_run_folder))

        if (code_runner_module.find_sandbox() is None
                or not code_runner_module.python_executable()):
            print("  skip: no OS sandbox or Python was found for the Custom code tests.")
        else:
            code_kind = code_runner_module.find_sandbox()[0]
            code_manager = servers_module.ServerManager(str(tmp / "code-profiles"))
            saved_code = code_manager.save({
                "name": "Code test", "template": "code", "mode": "code",
                "folder": str(code_site), "port": "0", "start": "server.py",
                "spa": "no", "read_only": "no", "cookies": "", "target": "",
                "command": "", "file": "",
            })
            started_code = code_manager.start(saved_code["file"])
            code_temp = ""
            try:
                with urllib.request.urlopen(started_code["url"],
                                            timeout=10) as response:
                    code_probe = json.loads(response.read().decode("utf-8"))
                code_real = os.path.realpath(str(code_site))
                code_port_text = str(started_code.get("port") or 0)
                code_entry = code_manager.running.get(saved_code["file"]) or {}
                code_temp = code_entry.get("temp_dir") or ""
                code_probe_temp = str(code_probe.get("temp_path") or "")
                code_temp_host = ""
                if (code_kind == "mac" and code_temp
                        and code_probe_temp.startswith(code_temp + os.sep)):
                    code_temp_host = code_probe_temp
                elif (code_kind != "mac" and code_temp
                        and code_probe_temp.startswith("/tmp/")):
                    code_temp_host = os.path.join(
                        code_temp, *code_probe_temp[len("/tmp/"):].split("/"))
                code_temp_expected = code_temp if code_kind == "mac" else "/tmp"
                code_temp_ok = (
                    bool(code_temp) and os.path.isdir(code_temp)
                    and os.path.realpath(code_temp) != code_real
                    and code_probe.get("temp_write") == "allowed"
                    and bool(code_probe_temp) and bool(code_temp_host)
                    and code_probe.get("env_tmp") == code_temp_expected
                    and os.path.isfile(code_temp_host)
                    and Path(code_temp_host).read_text(encoding="utf-8") == "temp ok")
                code_checks = [
                    ("custom code starts and serves its port",
                     bool(started_code.get("running"))
                     and int(started_code.get("port") or 0) > 0
                     and str(started_code.get("url") or "").startswith(
                         "http://127.0.0.1:")
                     and code_probe.get("env_port") == code_port_text
                     and code_probe.get("env_env_port") == code_port_text
                     and code_probe.get("argv") == [code_port_text],
                     repr(code_probe.get("argv"))),
                    ("custom code gets its folder and working folder",
                     code_probe.get("folder") == code_real
                     and code_probe.get("cwd") == code_real
                     and code_probe.get("env_folder") == code_real,
                     "%r %r" % (code_probe.get("folder"), code_probe.get("cwd"))),
                    ("custom code runs as the main Python file",
                     code_probe.get("name") == "__main__"
                     and str(code_probe.get("file") or "").endswith("server.py"),
                     repr(code_probe.get("file"))),
                    ("custom code can read its folder",
                     code_probe.get("read_own") == "hello from folder",
                     repr(code_probe.get("read_own"))),
                    ("custom code cannot write files in its folder",
                     str(code_probe.get("write_own") or "").startswith("blocked")
                     and not (code_site / "made.txt").exists(),
                     repr(code_probe.get("write_own"))),
                    ("custom code gets a writable private temp folder",
                     code_temp_ok,
                     "%r %r %r" % (code_temp, code_probe.get("env_tmp"),
                                   code_probe_temp)),
                    ("custom code cannot read outside files",
                     str(code_probe.get("read_outside") or "").startswith("blocked"),
                     repr(code_probe.get("read_outside"))),
                    ("custom code log shows its output",
                     "code log line" in (started_code.get("log") or ""),
                     repr((started_code.get("log") or "")[-120:])),
                ]
                if code_kind == "mac":
                    code_checks.append(("custom code cannot use another host",
                                        str(code_probe.get("outbound") or "").startswith("blocked"),
                                        repr(code_probe.get("outbound"))))
                    code_checks.append(("custom code cannot start other programs",
                                        str(code_probe.get("exec") or "").startswith("blocked"),
                                        repr(code_probe.get("exec"))))
                    code_checks.append(("custom code cannot write outside its temp folder",
                                        str(code_probe.get("write_outside_tmp") or "").startswith("blocked"),
                                        repr(code_probe.get("write_outside_tmp"))))
                for label, ok, detail in code_checks:
                    if not check(label, ok, detail):
                        failures.append(label)
            finally:
                code_manager.stop(saved_code["file"])
            if not check("custom code stops", code_manager.running == {}):
                failures.append("code stop")
            if not check("custom code removes its temp folder on stop",
                         bool(code_temp) and not os.path.exists(code_temp),
                         repr(code_temp)):
                failures.append("code temp stop cleanup")
            code_manager.delete(saved_code["file"])

            starter_saved = code_manager.save({
                "name": "Starter code", "template": "code", "mode": "code",
                "folder": str(starter_run_folder), "port": "0",
                "start": "server.py", "spa": "no", "read_only": "no",
                "cookies": "", "target": "", "command": "", "file": "",
            })
            starter_started = code_manager.start(starter_saved["file"])
            try:
                with urllib.request.urlopen(starter_started["url"],
                                            timeout=10) as response:
                    starter_home_body = response.read().decode("utf-8", "replace")
                with urllib.request.urlopen(starter_started["url"] + "data.txt",
                                            timeout=10) as response:
                    starter_data_body = response.read().decode("utf-8", "replace")
            finally:
                code_manager.stop(starter_saved["file"])
            if not check("Custom code starter serves the folder in the sandbox",
                         bool(starter_started.get("running"))
                         and "Starter home" in starter_home_body
                         and starter_data_body.strip() == "from folder"):
                failures.append("code starter run")
            code_manager.delete(starter_saved["file"])

            (code_site / "broken.py").write_text("def broken(:\n", encoding="utf-8")
            saved_broken = code_manager.save({
                "name": "Broken code", "template": "code", "mode": "code",
                "folder": str(code_site), "port": "0", "start": "broken.py",
                "spa": "no", "read_only": "no", "cookies": "", "target": "",
                "command": "", "file": "",
            })
            temps_before = {name for name in os.listdir(tempfile.gettempdir())
                            if name.startswith("sitegrab-code-tmp-")}
            try:
                code_manager.start(saved_broken["file"])
                broken_error = ""
            except ValueError as exc:
                broken_error = str(exc)
            temps_after = {name for name in os.listdir(tempfile.gettempdir())
                           if name.startswith("sitegrab-code-tmp-")}
            if not check("custom code with a syntax error reports the log",
                         "stopped at once" in broken_error
                         and "SyntaxError" in broken_error,
                         broken_error[-300:]):
                failures.append("code syntax error")
            if not check("custom code cleans its temp folder when start fails",
                         temps_after <= temps_before,
                         repr(sorted(temps_after - temps_before))):
                failures.append("code temp start cleanup")
            code_manager.delete(saved_broken["file"])

            (code_site / "locked.py").write_text(
                "import os, tempfile\n"
                "own = tempfile.mkdtemp(prefix='locked-')\n"
                "inner = os.path.join(own, 'inner')\n"
                "os.mkdir(inner)\n"
                "with open(os.path.join(inner, 'file.txt'), 'w', encoding='utf-8') as handle:\n"
                "    handle.write('x')\n"
                "os.chmod(inner, 0)\n"
                "os.chmod(own, 0)\n"
                "raise SystemExit(1)\n", encoding="utf-8")
            saved_locked = code_manager.save({
                "name": "Locked code", "template": "code", "mode": "code",
                "folder": str(code_site), "port": "0", "start": "locked.py",
                "spa": "no", "read_only": "no", "cookies": "", "target": "",
                "command": "", "file": "",
            })
            temps_before = {name for name in os.listdir(tempfile.gettempdir())
                            if name.startswith("sitegrab-code-tmp-")}
            try:
                code_manager.start(saved_locked["file"])
                locked_error = ""
            except ValueError as exc:
                locked_error = str(exc)
            temps_after = {name for name in os.listdir(tempfile.gettempdir())
                           if name.startswith("sitegrab-code-tmp-")}
            if not check("custom code cleans locked temp files when start fails",
                         "stopped at once" in locked_error
                         and temps_after <= temps_before,
                         "%r %r" % (locked_error[-120:],
                                      sorted(temps_after - temps_before))):
                failures.append("code temp locked start cleanup")
            code_manager.delete(saved_locked["file"])

            (code_site / "busy.py").write_text(
                "n = 0\nwhile True:\n    n += 1\n", encoding="utf-8")
            saved_busy = code_manager.save({
                "name": "Busy code", "template": "code", "mode": "code",
                "folder": str(code_site), "port": "0", "start": "busy.py",
                "spa": "no", "read_only": "no", "cookies": "", "target": "",
                "command": "", "file": "",
            })
            old_cpu = code_runner_module.CPU_SECONDS
            code_runner_module.CPU_SECONDS = 1
            try:
                try:
                    code_manager.start(saved_busy["file"])
                    busy_error = ""
                except ValueError as exc:
                    busy_error = str(exc)
            finally:
                code_runner_module.CPU_SECONDS = old_cpu
                code_manager.stop(saved_busy["file"])
            if not check("custom code stops after its CPU limit",
                         "stopped at once" in busy_error,
                         busy_error[-200:]):
                failures.append("code cpu limit")
            code_manager.delete(saved_busy["file"])

            busy_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            busy_listener.bind(("127.0.0.1", 0))
            busy_listener.listen(5)
            busy_listener_port = busy_listener.getsockname()[1]
            saved_port_busy = code_manager.save({
                "name": "Busy port", "template": "code", "mode": "code",
                "folder": str(code_site), "port": str(busy_listener_port),
                "start": "server.py", "spa": "no", "read_only": "no",
                "cookies": "", "target": "", "command": "", "file": "",
            })
            try:
                code_manager.start(saved_port_busy["file"])
                busy_port_error = ""
            except ValueError as exc:
                busy_port_error = str(exc)
            busy_listener.close()
            if not check("custom code says when its fixed port is in use",
                         "already in use" in busy_port_error, busy_port_error):
                failures.append("code fixed port busy")
            if not check("busy fixed port does not keep a running entry",
                         saved_port_busy["file"] not in code_manager.running):
                failures.append("code fixed port entry")
            code_manager.delete(saved_port_busy["file"])

            saved_dead = code_manager.save({
                "name": "Dead code", "template": "code", "mode": "code",
                "folder": str(code_site), "port": "0", "start": "server.py",
                "spa": "no", "read_only": "no", "cookies": "", "target": "",
                "command": "", "file": "",
            })
            code_manager.start(saved_dead["file"])
            with code_manager.lock:
                dead_entry = code_manager.running[saved_dead["file"]]
            dead_temp = dead_entry.get("temp_dir") or ""
            try:
                os.killpg(os.getpgid(dead_entry["server"].pid), 9)
            except OSError:
                dead_entry["server"].kill()
            dead_entry["server"].wait(timeout=3)
            status_items = code_manager.status()["servers"]
            dead_item = [item for item in status_items
                         if item.get("file") == saved_dead["file"]]
            try:
                code_manager.open(saved_dead["file"])
                dead_open_error = ""
            except ValueError as exc:
                dead_open_error = str(exc)
            if not check("a dead Custom code server is pruned from the list",
                         bool(dead_item) and dead_item[0].get("running") is False
                         and saved_dead["file"] not in code_manager.running,
                         repr(dead_item and dead_item[0].get("running"))):
                failures.append("code dead prune")
            if not check("a dead Custom code server does not open",
                         "Start that server first" in dead_open_error,
                         dead_open_error):
                failures.append("code dead open")
            if not check("a dead Custom code server removes its temp folder",
                         bool(dead_temp) and not os.path.exists(dead_temp),
                         repr(dead_temp)):
                failures.append("code temp dead cleanup")
            code_manager.delete(saved_dead["file"])

            leftovers = [name for name in os.listdir(code_manager.log_dir)
                         if name.endswith(".sb")]
            if not check("custom code removes its sandbox files", not leftovers,
                         repr(leftovers)):
                failures.append("code sb cleanup")
            outside_socket.close()

        print("\nAI filler")
        fake_ai = {"reply": "", "auth": ""}
        class FakeAI(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                fake_ai["auth"] = self.headers.get("Authorization") or ""
                body = json.dumps({"choices": [{"message": {
                    "content": fake_ai["reply"]}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        ai_server = ThreadingHTTPServer(("127.0.0.1", 0), FakeAI)
        ai_server.daemon_threads = True
        threading.Thread(target=ai_server.serve_forever, daemon=True).start()
        ai_base = "http://127.0.0.1:%d/v1" % ai_server.server_address[1]
        ai_settings = {"enabled": True, "provider": "local",
                       "base_url": ai_base, "model": "test"}
        try:
            fake_ai["reply"] = json.dumps({
                "name": "AI site", "port": 0, "start": "index.html",
                "spa": True, "note": "Ready",
            })
            ai_result = ai_module.fill("files", {"folder": str(server_site)},
                                       "fill the form", settings=ai_settings)
            if not check("AI fills only the selected fields",
                         ai_result["fields"].get("name") == "AI site"
                         and ai_result["fields"].get("spa") is True
                         and ai_result["note"] == "Ready"):
                failures.append("AI fill")
            fake_ai["reply"] = json.dumps({"name": "X", "command": "rm -rf /"})
            try:
                ai_module.fill("files", {"folder": str(server_site)},
                               "fill", settings=ai_settings)
                ai_extra = ""
            except ValueError as exc:
                ai_extra = str(exc)
            if not check("AI cannot add an extra field",
                         "not allowed" in ai_extra, ai_extra):
                failures.append("AI extra")
            fake_ai["reply"] = json.dumps({"mode": "open"})
            try:
                ai_module.fill("files", {"folder": str(server_site)},
                               "fill", settings=ai_settings)
                ai_type = ""
            except ValueError as exc:
                ai_type = str(exc)
            if not check("AI cannot change the template type",
                         "change the server type" in ai_type, ai_type):
                failures.append("AI type")
            fake_ai["reply"] = json.dumps({"start": "../secret"})
            try:
                ai_module.fill("files", {"folder": str(server_site)},
                               "fill", settings=ai_settings)
                ai_path = ""
            except ValueError as exc:
                ai_path = str(exc)
            if not check("AI start file must stay in the folder",
                         "inside the folder" in ai_path, ai_path):
                failures.append("AI path")
            fake_ai["reply"] = json.dumps({"start": "server.py"})
            ai_code = ai_module.fill("code", {"folder": str(server_site)},
                                     "fill", settings=ai_settings)
            if not check("AI can fill the Custom code Python file",
                         ai_code["fields"].get("start") == "server.py"):
                failures.append("AI code start")
            fake_ai["reply"] = json.dumps({"start": "notes.txt"})
            try:
                ai_module.fill("code", {"folder": str(server_site)},
                               "fill", settings=ai_settings)
                ai_code_bad = ""
            except ValueError as exc:
                ai_code_bad = str(exc)
            if not check("AI Custom code file must end in .py",
                         "must end in .py" in ai_code_bad, ai_code_bad):
                failures.append("AI code py")
            fake_ai["reply"] = json.dumps({"name": "Cloud site"})
            cloud_settings = dict(ai_settings, provider="cloud")
            ai_module.fill("files", {"folder": str(server_site)},
                           "fill", settings=cloud_settings, key="test-key")
            if not check("AI cloud sends the key as a header",
                         fake_ai["auth"] == "Bearer test-key", fake_ai["auth"]):
                failures.append("AI cloud key")
            try:
                ai_module.fill("files", {"folder": str(server_site)}, "fill",
                               settings={"enabled": False, "provider": "local",
                                         "base_url": ai_base, "model": "test"})
                ai_off = ""
            except ValueError as exc:
                ai_off = str(exc)
            if not check("AI off keeps the manual form working",
                         "AI is off" in ai_off, ai_off):
                failures.append("AI off")
            settings_file = tmp / "ai-settings.json"
            ai_module.save_settings({"enabled": True, "provider": "local",
                                     "base_url": ai_base, "model": "test"},
                                    path=str(settings_file))
            if not check("AI settings keep the key out",
                         "test-key" not in settings_file.read_text("utf-8")
                         and "key" not in settings_file.read_text("utf-8").lower()):
                failures.append("AI settings key")
        finally:
            ai_server.shutdown()
            ai_server.server_close()

        print("\nLocal servers panel")
        ui_site = tmp / "ui-site"
        ui_site.mkdir()
        (ui_site / "index.html").write_text("<h1>UI home</h1>\n", encoding="utf-8")
        ui_starter = tmp / "ui-starter"
        ui_starter.mkdir()
        (ui_starter / "index.html").write_text("<h1>Starter home</h1>\n",
                                                encoding="utf-8")
        ui_app = webui_module.App(str(tmp / "ui-downloads"), "",
                                  settings_path=str(tmp / "ui-preferences.json"))
        ui_app.servers = servers_module.ServerManager(str(tmp / "ui-profiles"))
        ui_page = ui_app.page()
        if not check("page has the Local servers panel and AI options",
                     "Local servers" in ui_page and "AI fill (optional)" in ui_page
                     and "server-folder" in ui_page):
            failures.append("server panel page")
        main_at = ui_page.find('<main id="main" tabindex="-1">')
        main_end = ui_page.find("</main>", main_at) if main_at >= 0 else -1
        header_at = ui_page.find("<header class=\"head\">")
        footer_at = ui_page.find("<footer>")
        if not check("page has main landmark and skip link",
                     header_at >= 0 and main_at > header_at
                     and 0 <= main_end < footer_at
                     and '<a class="skip-link" href="#main">Skip to main content</a>' in ui_page
                     and '<div class="logo" aria-hidden="true">↓</div>' in ui_page
                     and '<main id="main" tabindex="-1">' in ui_page):
            failures.append("page main landmark")
        if not check("page has visible keyboard focus styles",
                     ":focus-visible{outline:3px solid var(--accent);outline-offset:2px}" in ui_page
                     and "summary{cursor:pointer;font-size:13px;font-weight:600;color:var(--muted);outline:none}" not in ui_page
                     and "outline:2px solid var(--accent);outline-offset:1px" in ui_page
                     and "::placeholder{color:var(--muted);opacity:1}" in ui_page):
            failures.append("page keyboard focus styles")
        if not check("Saved sites shows a retry message on load failure",
                     'id="recent-error"' in ui_page
                     and 'role="alert"' in ui_page
                     and 'id="recent-error-text"' in ui_page
                     and 'id="recent-retry"' in ui_page
                     and '>Retry<' in ui_page
                     and "Saved sites could not load" in ui_page
                     and "then press Retry." in ui_page
                     and 'addEventListener("click", loadRecent)' in ui_page
                     and "the list is not important" not in ui_page
                     and 'open.setAttribute("aria-label", "Open " + site.name)' in ui_page
                     and 'folder.setAttribute("aria-label", "Show folder for " + site.name)' in ui_page
                     and 'remove.setAttribute("aria-label", "Delete " + site.name)' in ui_page
                     and "itemLabel" in ui_page):
            failures.append("page recent retry and labels")
        def contrast_ratio(first, second):
            def luminance(value):
                text = value.lstrip("#")
                rgb = [int(text[pos:pos + 2], 16) / 255.0 for pos in (0, 2, 4)]
                linear = [item / 12.92 if item <= 0.03928
                          else ((item + 0.055) / 1.055) ** 2.4 for item in rgb]
                return (0.2126 * linear[0] + 0.7152 * linear[1]
                        + 0.0722 * linear[2])
            light, dark = luminance(first), luminance(second)
            return (max(light, dark) + 0.05) / (min(light, dark) + 0.05)
        if not check("page contrast cases pass manual check",
                     "--accent:#0066cc;--primary-bg:#0066cc;--primary-hover:#005bb8" in ui_page
                     and "--accent:#0a84ff;--primary-bg:#0066cc;--primary-hover:#005bb8" in ui_page
                     and "--ok:#1a7f37" in ui_page
                     and "linear-gradient(160deg,#0066cc,#004a99)" in ui_page
                     and ".primary{background:var(--primary-bg);color:#fff;font-weight:600}" in ui_page
                     and ".primary:hover{background:var(--primary-hover)}" in ui_page
                     and "}.primary{" not in ui_page
                     and contrast_ratio("#ffffff", "#0066cc") >= 4.5
                     and contrast_ratio("#ffffff", "#004a99") >= 4.5
                     and contrast_ratio("#ffffff", "#005bb8") >= 4.5
                     and contrast_ratio("#1a7f37", "#ffffff") >= 4.5
                     and contrast_ratio("#1a7f37", "#f5f5f7") >= 4.5):
            failures.append("page contrast cases")
        advanced_at = ui_page.find('id="server-advanced"')
        advanced_end = (ui_page.find("</details>", advanced_at)
                        if advanced_at >= 0 else -1)
        advanced_part = (ui_page[advanced_at:advanced_end]
                         if 0 <= advanced_at < advanced_end else "")
        basic_part = ui_page[:advanced_at] if advanced_at >= 0 else ""
        advanced_fields = (
            'id="server-template"', 'id="server-template-desc"',
            'id="server-start-row"', 'id="server-starter"',
            'id="server-port-row"', 'id="server-target-row"',
            'id="server-cookies-row"', 'id="server-command-row"',
            'id="server-code-note"', 'id="server-spa-row"',
            'id="server-readonly-row"',
        )
        if not check("server form uses simple defaults and Advanced fields",
                     "Open uses saved local files by default" in ui_page
                     and "Nothing starts by itself" in ui_page
                     and 'id="server-name"' in basic_part
                     and 'id="server-folder"' in basic_part
                     and 'id="server-template"' not in basic_part
                     and 'id="server-port-row"' not in basic_part
                     and 'id="server-start-row"' not in basic_part
                     and 'id="server-advanced"' in ui_page
                     and all(field in advanced_part for field in advanced_fields)
                     and "function resetServerForm" in ui_page
                     and 'const DEFAULT_SERVER_TEMPLATE = "files"' in ui_page
                     and 'const defaultTemplate = serverTemplates[DEFAULT_SERVER_TEMPLATE]' in ui_page
                     and '$("server-advanced").open = false' in ui_page
                     and 'const simple = templateId === "files"' in ui_page
                     and 'if (!$("server-file").value) await checkFolder();' in ui_page
                     and '$("server-folder").addEventListener("change"' in ui_page):
            failures.append("server beginner form")
        if not check("server status and restart wording is plain",
                     "Running on this Mac" in ui_page
                     and "Stopped" in ui_page
                     and 'state.textContent = item.status;' in ui_page
                     and "stop it and start it again to use the new settings" in ui_page
                     and "This server is running on this Mac. Stop it and start it again" in ui_page
                     and "Stop it and start it again to use the new settings." in ui_page
                     and "The server is running on this Mac." in ui_page
                     and "The running local server restarted with the new connection." in ui_page
                     and "The running built-in viewer stopped. Press Open to use the new connection." in ui_page
                     and "connectionRunning" not in ui_page
                     and 'summary.textContent = "Advanced"' in ui_page
                     and 'logBox.className = "server-log-details"' in ui_page
                     and 'logLabel.textContent = "Log"' in ui_page
                     and '$("server-save").disabled = true;' in ui_page
                     and 'if ($("server-folder").value.trim() !== folder) return;' in ui_page):
            failures.append("server status wording")
        if not check("page Custom code is ready with its limits note",
                     "Custom code is a later phase" not in ui_page
                     and "Not ready" not in ui_page
                     and "Python file" in ui_page
                     and "cannot write files" in ui_page):
            failures.append("page custom code")
        if not check("page has the starter server button for Custom code",
                     'id="server-starter"' in ui_page
                     and "Write starter server.py" in ui_page
                     and "writeStarter" in ui_page
                     and "/api/servers/starter" in ui_page):
            failures.append("page starter button")
        if not check("page offers Save what I see now for Live site only",
                     'id="server-live-offer"' in ui_page
                     and 'id="server-save-live"' in ui_page
                     and "Save what I see now" in ui_page
                     and "/api/servers/save-live" in ui_page
                     and "function saveLiveCopy" in ui_page
                     and "showLiveOffer" in ui_page
                     and "server-cookies-row" in ui_page):
            failures.append("page save live copy")
        if not check("page shows size and Delete for recent downloads",
                     "function deleteSite" in ui_page
                     and "/api/recent/delete" in ui_page
                     and "fmtBytes(site.size)" in ui_page
                     and "This removes only this saved site's folder" in ui_page):
            failures.append("page recent delete")
        if not check("page Delete names a running server and keeps its server file",
                     "is running for this folder" in ui_page
                     and "server file stays saved" in ui_page
                     and "site.servers" in ui_page
                     and "stop_servers" in ui_page):
            failures.append("page recent delete server")
        if not check("page has Settings beside each saved site and links Open",
                     "openSiteSettings" in ui_page
                     and 'settings.textContent = "Settings"' in ui_page
                     and "Server settings for this saved site" in ui_page
                     and "Open uses this server configuration" in ui_page
                     and 'id="server-card"' in ui_page
                     and 'id="server-site-note"' in ui_page
                     and "site.server_file" in ui_page
                     and "settingsSite.name" in ui_page
                     and '$("server-folder").value = fresh.path' in ui_page
                     and "payload.site = settingsSite.name" in ui_page
                     and 'id="server-site-choice"' in ui_page
                     and "/api/servers/select" in ui_page
                     and "siteProfileChoices.length < 2" in ui_page
                     and "Choose a server profile" in ui_page
                     and "Several server profiles use the folder of" in ui_page
                     and "Choose server" in ui_page
                     and "savedSite.linked" in ui_page
                     and "Server: " in ui_page
                     and 'id="server-connection-row"' in ui_page
                     and 'id="server-connection-choices"' in ui_page
                     and 'id="server-connection-note"' in ui_page
                     and "Use saved files" in ui_page
                     and "Fill missing files from the live site" in ui_page
                     and "needs internet" in ui_page
                     and "Saved scripts can still make their own network requests" in ui_page
                     and "Live site only opens the live address, so it needs internet" in ui_page
                     and "This server type does not use the saved-files connection choice" in ui_page):
            failures.append("page site settings")
        if not check("page has Pause, Resume and queue controls",
                     'id="pause"' in ui_page and 'id="resume"' in ui_page
                     and 'id="queue-add"' in ui_page and 'id="queue-card"' in ui_page
                     and 'id="queue-list"' in ui_page and 'id="queue-start"' in ui_page
                     and "function addToQueue" in ui_page
                     and "function renderQueue" in ui_page
                     and "/api/pause" in ui_page and "/api/resume" in ui_page
                     and "/api/queue/add" in ui_page and "/api/queue/remove" in ui_page
                     and "/api/queue/clear" in ui_page and "/api/queue/start" in ui_page):
            failures.append("page queue controls")
        def flat_text(text):
            lines = []
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("#"):
                    line = line.lstrip("#").strip()
                lines.append(line.replace("`", ""))
            return " ".join(" ".join(lines).split())
        code_note = flat_text(code_runner_module.limits_note())
        doc_ok = all(
            code_note in flat_text((ROOT / rel).read_text(encoding="utf-8"))
            for rel in ("README.md", "sitegrab/templates/README.txt",
                        "sitegrab/templates/code.txt"))
        if not check("Custom code limits match in the page and docs",
                     doc_ok and code_note in flat_text(ui_page)):
            failures.append("code limits wording")
        old_cpu = code_runner_module.CPU_SECONDS
        old_log = code_runner_module.LOG_BYTES
        try:
            code_runner_module.CPU_SECONDS = 7
            code_runner_module.LOG_BYTES = 500_000
            changed_note = code_runner_module.limits_note()
        finally:
            code_runner_module.CPU_SECONDS = old_cpu
            code_runner_module.LOG_BYTES = old_log
        if not check("Custom code limits note follows the limit constants",
                     "7 seconds" in changed_note
                     and "500 KB of log output" in changed_note
                     and "100 KB or smaller" in changed_note):
            failures.append("code limits note values")
        if not check("page check flow clears the stale name and example URL",
                     "autoName" in ui_page
                     and "appliedTemplateId" in ui_page
                     and 'value = data.target || ""' in ui_page
                     and "editingFile" in ui_page):
            failures.append("page check flow")
        if not check("page has one Chrome render tick, on by default",
                     ui_page.count('id="render"') == 1
                     and '<input id="render" type="checkbox" checked>' in ui_page
                     and 'render_js: $("render").checked' in ui_page):
            failures.append("render tick")
        readme_text = (ROOT / "README.md").read_text("utf-8")
        if not check("page and README have the Chrome scroll option",
                     ui_page.count('id="render-scroll"') == 1
                     and '<input id="render-scroll" type="checkbox">' in ui_page
                     and 'render_scroll: $("render-scroll").checked' in ui_page
                     and "Scroll each page in Chrome" in ui_page
                     and "Scroll each page in Chrome" in readme_text
                     and "--render-scroll" in readme_text):
            failures.append("scroll option docs")
        if not check("page and README report the mode used after a download",
                     "Mode used: " in ui_page
                     and "result.render_mode_label" in ui_page
                     and 'result.render_mode === "chrome"' not in ui_page
                     and "Mode used: Chrome" in readme_text
                     and "Mode used: Basic mode" in readme_text):
            failures.append("mode used wording")
        if not check("page end report shows skipped count and reason",
                     "function skipReport(result)" in ui_page
                     and 'typeof result.skip_report === "string"' in ui_page
                     and "Skipped 0." in ui_page
                     and "started.warning" in ui_page):
            failures.append("page skip report")
        if not check("page completion explains offline limits and lists details",
                     "Download complete. Some features may still need the original website." in ui_page
                     and "Failed files (" in ui_page
                     and "result.skipped_messages" in ui_page
                     and "Possible live requests found by the folder check:" in ui_page
                     and "The folder check found no live requests in the saved files." in ui_page
                     and "result.live_check" in ui_page
                     and "Folder check: " in ui_page
                     and "check.reason" in ui_page):
            failures.append("page completion limits")
        if not check("page treats the folder check as a hint",
                     "Hint: likely " in ui_page
                     and "data.hint" in ui_page
                     and "Possible live requests:" in ui_page
                     and "cannot find every request that a script builds" in ui_page):
            failures.append("page check hint")
        if not check("page has the page picker before download",
                     'id="picker"' in ui_page
                     and 'id="picker-groups"' in ui_page
                     and "Choose pages" in ui_page
                     and "Download selected pages" in ui_page
                     and "function showPicker(data)" in ui_page
                     and "/api/discover" in ui_page
                     and "/api/discover/cancel" in ui_page
                     and "selected_pages" in ui_page
                     and "Finding pages…" in ui_page
                     and "links and sitemaps" in ui_page):
            failures.append("page picker markup")
        if not check("page has the focused home screen and grouped download options",
                     '<h2 id="home-title">Save a website</h2>' in ui_page
                     and 'placeholder="Enter website address"' in ui_page
                     and '>Find pages</button>' in ui_page
                     and "Find pages tells SiteGrab" in ui_page
                     and "Save to:" in ui_page
                     and '>Change</button>' in ui_page
                     and '<summary>More download options</summary>' in ui_page
                     and "<h3>Pages</h3>" in ui_page
                     and "<h3>Content</h3>" in ui_page
                     and "<h3>Advanced</h3>" in ui_page
                     and "request speed" in ui_page):
            failures.append("home screen redesign")
        if not check("page has the clear page-selection screen",
                     '<h2 id="picker-title">Choose what to save</h2>' in ui_page
                     and 'id="picker-search"' in ui_page
                     and 'placeholder="Search pages..."' in ui_page
                     and 'id="picker-all"' in ui_page
                     and "> All pages</label>" in ui_page
                     and 'id="picker-selected"' in ui_page
                     and 'id="picker-estimate"' in ui_page
                     and "Estimated pages to save:" in ui_page
                     and "Images and styles used by selected pages are included." in ui_page
                     and 'id="picker-cancel"' in ui_page
                     and '>Back</button>' in ui_page
                     and "function filterPicker()" in ui_page
                     and "Keep the selected pages visible" not in ui_page
                     and "choose what to save" in ui_page.lower()):
            failures.append("picker screen redesign")
        if not check("page has the compact progress card and queue positions",
                     '<h2 id="job-title" class="job-title">Download progress</h2>' in ui_page
                     and 'id="job-stage"' in ui_page
                     and 'id="job-elapsed"' in ui_page
                     and 'id="job-activity"' in ui_page
                     and 'id="log-details"' in ui_page
                     and '<summary>Details</summary>' in ui_page
                     and "Finding pages" in ui_page and "Downloading" in ui_page
                     and "Preparing the copy" in ui_page
                     and "Current stage" in ui_page
                     and "Elapsed time" in ui_page
                     and 'id="job-activity"' in ui_page
                     and ("Current activity" in ui_page or "activity" in ui_page)
                     and "Position " in ui_page and '" of "' in ui_page
                     and "removeQueued(item.id)" in ui_page):
            failures.append("progress card redesign")
        if not check("Saved sites is a library with search, sort and More actions",
                     '<h2 id="recent-title">Saved sites</h2>' in ui_page
                     and 'id="library-search"' in ui_page
                     and 'id="library-sort"' in ui_page
                     and '<option value="modified">Last updated</option>' in ui_page
                     and '<option value="name">Name</option>' in ui_page
                     and '<option value="size">Size</option>' in ui_page
                     and 'site.textContent = "Last updated: "' not in ui_page
                     and "date.textContent = \"Last updated: \" + fmtDateShort(site.modified)" in ui_page
                     and 'open.textContent = "Open"' in ui_page
                     and 'settings.textContent = "Settings"' in ui_page
                     and 'update.textContent = "Update"' in ui_page
                     and 'moreSummary.textContent = "More"' in ui_page
                     and 'folder.textContent = "Show folder"' in ui_page
                     and 'remove.textContent = "Delete"' in ui_page
                     and "function renderLibrary()" in ui_page
                     and "library-sort" in ui_page
                     and "function updateSite(site)" in ui_page
                     and '"/api/recent/update"' in ui_page):
            failures.append("saved sites library")
        if not check("site settings has Overview, Opening, Connection, Next update and Advanced",
                     '<h3 id="site-overview-title">Overview</h3>' in ui_page
                     and 'id="site-url"' in ui_page and 'id="site-folder-view"' in ui_page
                     and 'id="site-size"' in ui_page and 'id="site-updated"' in ui_page
                     and 'id="site-start-view"' in ui_page
                     and '<h3 id="site-opening-title">Opening</h3>' in ui_page
                     and 'id="site-start-choice"' in ui_page
                     and 'id="site-server-status"' in ui_page
                     and 'id="site-open"' in ui_page
                     and 'id="site-start-server"' in ui_page
                     and 'id="site-stop-server"' in ui_page
                     and '<h3 id="site-connection-title">Connection</h3>' in ui_page
                     and "Use saved files" in ui_page
                     and "Fill missing files from the live site" in ui_page
                     and '<h3 id="site-update-title">Next update</h3>' in ui_page
                     and "Used for the next update." in ui_page
                     and 'id="site-update-depth"' in ui_page
                     and 'id="site-update-selected"' in ui_page
                     and 'id="site-update-render"' in ui_page
                     and 'id="site-update-save"' in ui_page
                     and 'id="site-server-config"' in ui_page
                     and "/api/recent/update-settings" in ui_page
                     and "/api/recent/start" in ui_page
                     and "Selected server configuration: " in ui_page):
            failures.append("site settings redesign")
        if not check("app settings covers defaults, appearance, browser, profiles and restore",
                     '<h2 id="settings-title">App settings</h2>' in ui_page
                     and 'id="settings-folder"' in ui_page
                     and 'id="settings-depth"' in ui_page and 'id="settings-pages"' in ui_page
                     and 'id="settings-threads"' in ui_page and 'id="settings-wait"' in ui_page
                     and 'id="settings-overwrite"' in ui_page and 'id="settings-sitemap"' in ui_page
                     and 'id="settings-ignore-robots"' in ui_page and 'id="settings-cookies"' in ui_page
                     and 'id="settings-user-agent"' in ui_page and 'id="settings-include"' in ui_page
                     and 'id="settings-exclude"' in ui_page
                     and 'id="settings-theme"' in ui_page and 'id="settings-text-size"' in ui_page
                     and 'id="settings-browser"' in ui_page and 'id="settings-chrome"' in ui_page
                     and 'id="settings-profiles"' in ui_page
                     and 'id="restore-defaults"' in ui_page
                     and "Restore defaults resets the default download folder, download options, appearance, text size, default browser and Chrome location." in ui_page
                     and "Saved sites and server profiles do not change." in ui_page
                     and "/api/preferences" in ui_page
                     and "function loadPreferences" in ui_page
                     and "function applyAppearance" in ui_page
                     and "data-text-size" in ui_page
                     and "Manage standalone server profiles" in ui_page):
            failures.append("app settings redesign")
        if not check("page layout adapts to narrow windows without hiding actions",
                     "@media (max-width:720px)" in ui_page
                     and "@media (max-width:560px)" in ui_page
                     and ".site-actions{display:flex" in ui_page
                     and ".site-actions{width:100%" in ui_page
                     and ".more-actions{display:flex" in ui_page
                     and "html[data-theme=\"dark\"]" in ui_page
                     and "html[data-theme=\"light\"]" in ui_page):
            failures.append("responsive and theme layout")
        ui_server = ThreadingHTTPServer(("127.0.0.1", 0),
                                        webui_module.make_handler(ui_app))
        ui_server.daemon_threads = True
        threading.Thread(target=ui_server.serve_forever, daemon=True).start()

        def ui_call(path, body=None):
            headers = {"X-SiteGrab": ui_app.token}
            data = None
            if body is not None:
                headers["Content-Type"] = "application/json"
                data = json.dumps(body).encode("utf-8")
            request = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (ui_server.server_address[1], path),
                data=data, headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    return response.status, json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                try:
                    payload = json.loads(exc.read().decode("utf-8"))
                except ValueError:
                    payload = {}
                return exc.code, payload

        try:
            status, ui_data = ui_call("/api/servers")
            if not check("server panel API lists every template",
                         status == 200 and len(ui_data.get("templates") or []) == 11,
                         repr(status)):
                failures.append("server panel API")
            status, ui_check = ui_call("/api/servers/check", {"folder": str(ui_site)})
            if not check("server panel check recommends Files",
                         status == 200 and ui_check.get("template") == "files",
                         repr(ui_check)[:200]):
                failures.append("server panel check")
            status, ui_code = ui_call("/api/servers/check",
                                      {"folder": str(code_mixed),
                                       "template": "code"})
            if not check("server panel check keeps Custom code when chosen",
                         status == 200 and ui_code.get("template") == "code"
                         and ui_code.get("start") == "server.py",
                         repr(ui_code)[:200]):
                failures.append("server panel code check")
            status, ui_starter_data = ui_call("/api/servers/starter",
                                              {"folder": str(ui_starter)})
            ui_starter_file = ui_starter / "server.py"
            if not check("server panel writes a starter server.py",
                         status == 200 and ui_starter_data.get("created") is True
                         and ui_starter_data.get("start") == "server.py"
                         and ui_starter_file.is_file()
                         and ui_starter_file.read_text(encoding="utf-8")
                         == code_runner_module.starter_server_text()):
                failures.append("server panel starter")
            status, ui_starter_again = ui_call("/api/servers/starter",
                                               {"folder": str(ui_starter)})
            if not check("starter button keeps an existing server.py",
                         status == 200
                         and ui_starter_again.get("created") is False
                         and ui_starter_file.read_text(encoding="utf-8")
                         == code_runner_module.starter_server_text()):
                failures.append("server panel starter existing")
            status, ui_starter_bad = ui_call("/api/servers/starter",
                                             {"folder": str(tmp / "no-such-ui-folder")})
            if not check("starter button reports a missing folder",
                         status == 400
                         and "not there" in (ui_starter_bad.get("error") or "")):
                failures.append("server panel starter missing")
            status, ui_live = ui_call("/api/servers/check", {"folder": str(ws_site)})
            if not check("server panel check says a live server is needed",
                         status == 200 and ui_live.get("needs_live") is True
                         and ui_live.get("message") == servers_module.NEEDS_LIVE
                         and servers_module.NEEDS_LIVE in (ui_live.get("reason") or "")):
                failures.append("server panel live check")
            live_template = next((item for item in ui_data.get("templates") or []
                                  if item.get("id") == "live-only"), {})
            status, ui_live_saved = ui_call("/api/servers/check",
                                            {"folder": str(ws_saved)})
            live_fields = dict(live_template.get("fields") or {})
            live_fields.update({
                "file": "", "name": "Live check test", "folder": str(ws_saved),
                "port": "0", "start": ui_live_saved.get("start") or "",
                "target": ui_live_saved.get("target") or "",
            })
            status, ui_live_save = ui_call("/api/servers/save", live_fields)
            live_file = (ui_live_save.get("saved") or {}).get("file")
            if not check("check then save works for a live-only folder",
                         status == 200 and bool(live_file)
                         and ui_live_saved.get("needs_live") is True
                         and ui_live_saved.get("target")
                         == "https://real.example.org/app/",
                         repr(ui_live_save)[:200]):
                failures.append("server panel live handoff")
            if live_file:
                real_open_url = servers_module.open_url
                servers_module.open_url = lambda url: True
                try:
                    status, ui_live_started = ui_call("/api/servers/start",
                                                      {"file": live_file})
                finally:
                    servers_module.open_url = real_open_url
                started_live = ui_live_started.get("server") or {}
                if not check("check then start opens the saved live address",
                             status == 200
                             and started_live.get("url")
                             == "https://real.example.org/app/",
                             repr(ui_live_started)[:200]):
                    failures.append("server panel live start")
                ui_call("/api/servers/delete", {"file": live_file})
            status, ui_live_copy_empty = ui_call("/api/servers/save-live",
                                                 {"target": ""})
            if not check("Save what I see now needs a live address",
                         status == 400
                         and "live address" in (ui_live_copy_empty.get("error") or "")
                         .lower(), repr(ui_live_copy_empty)):
                failures.append("save live copy empty")
            if webui_module.render.find_browser():
                ui_copy_cookies = tmp / "ui-copy-cookies.json"
                ui_copy_cookies.write_text(json.dumps({"cookies": [{
                    "name": "pass", "value": "yes",
                    "domain": "127.0.0.1", "path": "/",
                }]}), encoding="utf-8")
                status, ui_copy = ui_call("/api/servers/save-live", {
                    "target": url + "receipt.html",
                    "cookies": str(ui_copy_cookies),
                })
                ui_copy_dir = Path(ui_copy.get("site_dir") or tmp / "ui-copy-missing")
                ui_copy_page = Path(ui_copy.get("start_file") or tmp / "ui-copy-missing.html")
                ui_copy_text = (ui_copy_page.read_text("utf-8")
                                if ui_copy_page.is_file() else "")
                status_recent, ui_copy_recent = ui_call("/api/recent")
                if not check("server panel saves a read-only copy of a live page",
                             status == 200 and ui_copy.get("read_only") is True
                             and ui_copy_dir.is_dir()
                             and "Receipt 42" in ui_copy_text
                             and "Read-only copy" in ui_copy_text
                             and status_recent == 200
                             and any(item.get("read_only") is True
                                     and item.get("path") == str(ui_copy_dir)
                                     for item in ui_copy_recent.get("sites") or []),
                             repr(ui_copy)[:200]):
                    failures.append("server panel save live copy")
            else:
                print("  skip: Google Chrome was not found for Save what I see now.")
            ui_delete_site = tmp / "ui-downloads" / "delete-me"
            (ui_delete_site / "sub").mkdir(parents=True, exist_ok=True)
            (ui_delete_site / "index.html").write_text("<h1>Delete me</h1>",
                                                       encoding="utf-8")
            (ui_delete_site / ".sitegrab").write_text(
                json.dumps({"url": "https://delete.example/", "start": "index.html"}),
                encoding="utf-8")
            (ui_delete_site / "sub" / "data.bin").write_bytes(b"x" * 2048)
            ui_unrelated = tmp / "ui-downloads" / "My Taxes"
            ui_unrelated.mkdir(exist_ok=True)
            (ui_unrelated / "return.pdf").write_bytes(b"%PDF-1.4 keep")
            ui_delete_size = sum(p.stat().st_size for p in ui_delete_site.rglob("*")
                                 if p.is_file())
            ui_outside = tmp / "outside-keep"
            ui_outside.mkdir(exist_ok=True)
            (ui_outside / "keep.txt").write_text("keep", encoding="utf-8")
            ui_link = tmp / "ui-downloads" / "link-out"
            try:
                ui_link.symlink_to(ui_outside, target_is_directory=True)
            except OSError:
                ui_link = None
            ui_hidden = tmp / "ui-downloads" / ".hidden-site"
            ui_hidden.mkdir(exist_ok=True)
            (ui_hidden / "index.html").write_text("hidden", encoding="utf-8")
            for many_index in range(21):
                many_dir = tmp / "ui-downloads" / ("many-%02d" % many_index)
                many_dir.mkdir(exist_ok=True)
                (many_dir / "index.html").write_text("many", encoding="utf-8")
            status, ui_recent_size = ui_call("/api/recent")
            recent_names = {item.get("name") for item in ui_recent_size.get("sites") or []}
            delete_item = next((item for item in ui_recent_size.get("sites") or []
                                if item.get("name") == "delete-me"), {})
            if not check("recent downloads show the size of each saved site",
                         status == 200 and delete_item.get("size") == ui_delete_size
                         and ui_delete_size > 2048
                         and "My Taxes" not in recent_names
                         and all(("many-%02d" % i) in recent_names for i in range(21)),
                         repr(delete_item)[:200]):
                failures.append("recent size")
            ui_app.running = True
            try:
                status, ui_delete_busy = ui_call("/api/recent/delete",
                                                 {"name": "delete-me"})
            finally:
                ui_app.running = False
            if not check("Delete waits for a running download",
                         status == 400 and ui_delete_site.is_dir()
                         and "running" in (ui_delete_busy.get("error") or "").lower(),
                         repr(ui_delete_busy)[:200]):
                failures.append("delete busy")
            status, ui_delete_outside = ui_call("/api/recent/delete",
                                                {"name": "../outside-keep"})
            status_link = 400
            ui_delete_link = {}
            if ui_link is not None:
                status_link, ui_delete_link = ui_call("/api/recent/delete",
                                                      {"name": "link-out"})
            status_hidden, ui_delete_hidden = ui_call("/api/recent/delete",
                                                      {"name": ".hidden-site"})
            status_unrelated, ui_delete_unrelated = ui_call(
                "/api/recent/delete", {"name": "My Taxes"})
            if not check("Delete refuses folders outside the download folder",
                         status == 400 and status_link == 400 and status_hidden == 400
                         and status_unrelated == 400
                         and (ui_outside / "keep.txt").is_file()
                         and (ui_unrelated / "return.pdf").is_file()
                         and ui_hidden.is_dir() and ui_delete_site.is_dir(),
                         repr(ui_delete_outside)[:200]):
                failures.append("delete safety")
            status, ui_deleted = ui_call("/api/recent/delete", {"name": "delete-me"})
            status_after, ui_recent_after = ui_call("/api/recent")
            if not check("Delete removes only that saved site folder",
                         status == 200 and ui_deleted.get("ok") is True
                         and ui_deleted.get("freed") == ui_delete_size
                         and not ui_delete_site.exists()
                         and (ui_outside / "keep.txt").is_file()
                         and ui_hidden.is_dir()
                         and status_after == 200
                         and not any(item.get("name") == "delete-me"
                                     for item in ui_recent_after.get("sites") or []),
                         repr(ui_deleted)[:200]):
                failures.append("delete site")
            ui_server_site = tmp / "ui-downloads" / "server-delete"
            ui_server_site.mkdir(parents=True, exist_ok=True)
            (ui_server_site / "index.html").write_text("<h1>Server site</h1>",
                                                       encoding="utf-8")
            (ui_server_site / ".sitegrab").write_text(
                json.dumps({"url": "https://server-delete.example/",
                            "start": "index.html"}),
                encoding="utf-8")
            status, ui_server_saved = ui_call("/api/servers/save", {
                "name": "Delete test server", "template": "files",
                "mode": "files", "folder": str(ui_server_site), "port": "0",
                "start": "index.html", "spa": "no", "read_only": "no",
                "cookies": "", "target": "", "command": "", "file": "",
            })
            server_delete_file = (ui_server_saved.get("saved") or {}).get("file") or ""
            status_start, ui_server_started = ui_call(
                "/api/servers/start", {"file": server_delete_file})
            server_delete_url = ((ui_server_started.get("server") or {}).get("url")
                                 or "")
            served_before = False
            if server_delete_url:
                try:
                    with urllib.request.urlopen(server_delete_url, timeout=10) as response:
                        served_before = b"Server site" in response.read()
                except OSError:
                    served_before = False
            status_srv_recent, ui_srv_recent = ui_call("/api/recent")
            srv_recent_item = next((item for item in ui_srv_recent.get("sites") or []
                                    if item.get("name") == "server-delete"), {})
            if not check("recent downloads show a saved server that uses the site",
                         status == 200 and bool(server_delete_file)
                         and status_start == 200
                         and served_before
                         and any(item.get("file") == server_delete_file
                                 and item.get("name") == "Delete test server"
                                 and item.get("running") is True
                                 for item in srv_recent_item.get("servers") or []),
                         repr(srv_recent_item)[:300]):
                failures.append("recent site server")
            status_block, ui_delete_blocked = ui_call(
                "/api/recent/delete", {"name": "server-delete"})
            status_srv_block, ui_srv_block = ui_call("/api/servers")
            block_running = any(
                item.get("file") == server_delete_file
                and item.get("running") is True
                for item in ui_srv_block.get("servers") or [])
            served_blocked = False
            if server_delete_url:
                try:
                    with urllib.request.urlopen(server_delete_url, timeout=10) as response:
                        served_blocked = b"Server site" in response.read()
                except OSError:
                    served_blocked = False
            block_error = (ui_delete_blocked.get("error") or "").lower()
            if not check("Delete asks to stop a running server first",
                         status_block == 400 and ui_server_site.is_dir()
                         and "delete test server" in block_error
                         and "running" in block_error
                         and "stays saved" in block_error
                         and status_srv_block == 200 and block_running
                         and served_blocked,
                         repr(ui_delete_blocked)[:240]):
                failures.append("delete running server block")
            status_stop, ui_delete_stopped = ui_call(
                "/api/recent/delete",
                {"name": "server-delete",
                 "stop_servers": [server_delete_file]})
            status_srv_after, ui_srv_after = ui_call("/api/servers")
            after_running = any(
                item.get("file") == server_delete_file
                and item.get("running") is True
                for item in ui_srv_after.get("servers") or [])
            port_closed = False
            if server_delete_url:
                try:
                    with urllib.request.urlopen(server_delete_url, timeout=2) as response:
                        response.read()
                except OSError:
                    port_closed = True
            server_profile = tmp / "ui-profiles" / server_delete_file
            if not check("Delete stops the running server and keeps its server file",
                         status_stop == 200 and ui_delete_stopped.get("ok") is True
                         and (ui_delete_stopped.get("stopped_servers") or [])
                         == ["Delete test server"]
                         and not ui_server_site.exists()
                         and status_srv_after == 200 and not after_running
                         and port_closed and server_delete_file
                         and server_profile.is_file()
                         and "Delete test server" in server_profile.read_text(
                             encoding="utf-8"),
                         repr(ui_delete_stopped)[:300]):
                failures.append("delete running server stop")
            if server_delete_file:
                ui_call("/api/servers/delete", {"file": server_delete_file})
            status, ui_plain_login = ui_call("/api/servers/check",
                                             {"folder": str(login_plain)})
            plain_fields = dict(live_template.get("fields") or {})
            plain_fields.update({
                "file": "", "name": "Login check test",
                "folder": str(login_plain), "port": "0",
                "start": ui_plain_login.get("start") or "",
                "target": "https://example.com/",
            })
            status, ui_plain_save = ui_call("/api/servers/save", plain_fields)
            plain_file = (ui_plain_save.get("saved") or {}).get("file")
            if not check("check then save works for a sign-in folder",
                         ui_plain_login.get("needs_live") is True
                         and status == 200 and bool(plain_file),
                         repr(ui_plain_save)[:200]):
                failures.append("server panel login handoff")
            if plain_file:
                ui_call("/api/servers/delete", {"file": plain_file})
            pick_site = tmp / "ui-downloads" / paths_module.site_key(url)
            status, pick_begin = ui_call("/api/discover", {
                "url": url, "depth": 1, "pages": 100, "threads": 4,
                "sitemap": True, "render_js": False, "ignore_robots": False,
            })
            if status == 200 and ui_app.thread is not None:
                ui_app.thread.join(timeout=30)
            status, pick_state = ui_call("/api/status")
            pick_data = pick_state.get("discovery") or {}
            pick_urls = {item.get("url") for item in pick_data.get("pages") or []}
            if not check("page picker API finds pages from links and sitemaps",
                         pick_begin.get("ok") is True
                         and pick_state.get("action") == "discover"
                         and not pick_state.get("running")
                         and url in pick_urls
                         and url + "about/" in pick_urls
                         and url + "unlinked.html" in pick_urls
                         and url + "secret/page.html" not in pick_urls
                         and not pick_site.exists(),
                         repr(list(pick_urls)[:6])[:200]):
                failures.append("page picker API discover")
            status, pick_cancel = ui_call("/api/discover/cancel", {})
            status, pick_cleared = ui_call("/api/status")
            if not check("page picker Cancel clears the list",
                         pick_cancel.get("ok") is True
                         and pick_cleared.get("discovery") is None,
                         repr(pick_cleared.get("discovery"))[:120]):
                failures.append("page picker API cancel")
            status, pick_stop = ui_call("/api/start", {
                "url": url, "depth": 1, "pages": 100, "threads": 4,
                "sitemap": True, "render_js": False, "ignore_robots": False,
                "selected_pages": [url + "about/"],
            })
            if status == 200 and ui_app.thread is not None:
                ui_app.thread.join(timeout=30)
            status, pick_done = ui_call("/api/status")
            pick_result = pick_done.get("result") or {}
            if not check("page picker API downloads only the picked pages",
                         pick_stop.get("ok") is True
                         and pick_done.get("action") == "download"
                         and pick_result.get("pages") == 1
                         and (pick_site / "about" / "index.html").exists()
                         and (pick_site / "img" / "pic.png").exists()
                         and not (pick_site / "index.html").exists()
                         and not (pick_site / "lazy.html").exists()
                         and not (pick_site / "unlinked.html").exists(),
                         "%r %r" % (pick_result.get("pages"),
                                    pick_result.get("errors"))):
                failures.append("page picker API download")
            status, pick_empty = ui_call("/api/start", {
                "url": url, "selected_pages": [],
            })
            if not check("page picker API needs at least one picked page",
                         status == 400
                         and "Pick at least one page" in (pick_empty.get("error") or ""),
                         repr(pick_empty)):
                failures.append("page picker API empty")
            status, pick_unsafe = ui_call("/api/start", {
                "url": url, "selected_pages": [url + "api/delete"],
            })
            if not check("page picker API rejects unsafe selected pages",
                         status == 400
                         and "Pick at least one page" in (pick_unsafe.get("error") or ""),
                         repr(pick_unsafe)):
                failures.append("page picker API unsafe")
            status, pick_binary = ui_call("/api/start", {
                "url": url, "selected_pages": [url + "only-sitemap.pdf"],
            })
            if not check("page picker API rejects binary selected files",
                         status == 400
                         and "Pick at least one page" in (pick_binary.get("error") or ""),
                         repr(pick_binary)):
                failures.append("page picker API binary")
            def ui_wait_status(predicate, timeout=15.0):
                deadline = time.time() + timeout
                last = {}
                while time.time() < deadline:
                    code, data = ui_call("/api/status")
                    if code == 200:
                        last = data
                        if predicate(data):
                            return data
                    time.sleep(0.05)
                return last

            slow_url = url + "slowstart.html"
            about_url = url + "about/"
            docs_url = url + "docs/page.html"
            queue_payload = {
                "render_js": False, "render_scroll": False, "depth": 0,
                "pages": 10, "threads": 2, "wait": 0, "sitemap": False,
                "ignore_robots": True, "external": False, "overwrite": False,
                "user_agent": "", "cookies": "", "include": "", "exclude": "",
            }
            status, ui_pause_idle = ui_call("/api/pause", {})
            status_resume_idle, ui_resume_idle = ui_call("/api/resume", {})
            if not check("Pause and Resume need a download",
                         status == 400 and status_resume_idle == 400
                         and "pause" in (ui_pause_idle.get("error") or "").lower()
                         and "resume" in (ui_resume_idle.get("error") or "").lower(),
                         repr(ui_pause_idle) + repr(ui_resume_idle)):
                failures.append("pause idle")
            slow_payload = dict(queue_payload, url=slow_url, depth=1)
            status, ui_slow_start = ui_call("/api/start", slow_payload)
            slow_site = tmp / "ui-downloads" / paths_module.site_key(slow_url)
            ui_wait_status(lambda data: (slow_site / "slowstart.html").is_file(), 10)
            status, ui_paused = ui_call("/api/pause", {})
            paused_state = ui_wait_status(lambda data: data.get("paused") is True, 10)
            slow_manifest = {}
            try:
                slow_manifest = json.loads(
                    (slow_site / "manifest.json").read_text("utf-8"))
            except (OSError, ValueError):
                pass
            slow_entries = (slow_manifest.get("entries")
                            if isinstance(slow_manifest, dict) else {})
            slow_entry = (slow_entries or {}).get(url + "slow.html", {})
            if not check("Pause stops a download and keeps saved files",
                         status == 200 and ui_paused.get("ok") is True
                         and paused_state.get("paused") is True
                         and paused_state.get("running") is False
                         and paused_state.get("paused_url") == slow_url
                         and (slow_site / "slowstart.html").is_file()
                         and slow_entry.get("status") == "pending",
                         repr(paused_state)[:240]):
                failures.append("pause keeps partial")
            status, ui_q1 = ui_call("/api/queue/add",
                                    dict(queue_payload, url=about_url))
            status2, ui_q2 = ui_call("/api/queue/add",
                                     dict(queue_payload, url=docs_url))
            status_bad, ui_q_bad = ui_call("/api/queue/add",
                                           dict(queue_payload, url=""))
            status_re, ui_q_re = ui_call("/api/queue/add",
                                         dict(queue_payload, url=about_url,
                                              include="["))
            q2_id = ui_q2.get("id")
            status_rm, ui_q_rm = ui_call("/api/queue/remove", {"id": q2_id})
            status_state, ui_q_state = ui_call("/api/status")
            q_urls = [item.get("url") for item in ui_q_state.get("queue") or []]
            if not check("Queue lines up addresses while a download is paused",
                         status == 200 and status2 == 200
                         and ui_q1.get("started") is False
                         and ui_q2.get("started") is False
                         and status_bad == 400 and status_re == 400
                         and status_rm == 200
                         and q_urls == [about_url]
                         and ui_q_state.get("paused") is True,
                         repr(ui_q_state.get("queue"))[:240]):
                failures.append("queue add remove")
            status, ui_q3 = ui_call("/api/queue/add",
                                    dict(queue_payload, url=docs_url))
            status_clear, ui_q_clear = ui_call("/api/queue/clear", {})
            status, ui_q4 = ui_call("/api/queue/add",
                                    dict(queue_payload, url=about_url))
            ui_restart = webui_module.App(str(tmp / "ui-downloads"))
            restart_state = ui_restart.status()
            if not check("Paused download and queue survive an app restart",
                         status_clear == 200 and status == 200
                         and restart_state.get("paused") is True
                         and restart_state.get("paused_url") == slow_url
                         and [item.get("url") for item in restart_state.get("queue") or []]
                         == [about_url],
                         repr(restart_state)[:240]):
                failures.append("queue persistence")
            status, ui_resumed = ui_call("/api/resume", {})
            done_state = ui_wait_status(
                lambda data: (not data.get("running") and not data.get("paused")
                              and not data.get("queue")), 20)
            about_site = tmp / "ui-downloads" / paths_module.site_key(about_url)
            if not check("Resume continues the paused download and then the queue",
                         status == 200 and ui_resumed.get("ok") is True
                         and (slow_site / "slow.html").is_file()
                         and (about_site / "about" / "index.html").is_file()
                         and done_state.get("paused") is False
                         and done_state.get("running") is False
                         and not done_state.get("queue"),
                         repr(done_state)[:240]):
                failures.append("resume queue")
            status, ui_slow2 = ui_call("/api/start", slow_payload)
            ui_wait_status(lambda data: data.get("running") is True, 5)
            time.sleep(0.2)
            status, ui_pause2 = ui_call("/api/pause", {})
            paused2 = ui_wait_status(lambda data: data.get("paused") is True, 10)
            status, ui_q5 = ui_call("/api/queue/add",
                                    dict(queue_payload, url=docs_url))
            status, ui_stop_paused = ui_call("/api/stop", {})
            docs_done = ui_wait_status(
                lambda data: (not data.get("running") and not data.get("paused")
                              and not data.get("queue")), 20)
            if not check("Stop drops a paused download and starts the next queued address",
                         status == 200 and paused2.get("paused") is True
                         and ui_q5.get("started") is False
                         and (slow_site / "docs" / "page.html").is_file()
                         and docs_done.get("paused") is False
                         and not docs_done.get("queue"),
                         repr(docs_done)[:240]):
                failures.append("stop paused queue")
            bad_root = tmp / "ui-queue-bad"
            bad_root.mkdir()
            (bad_root / ".sitegrab-queue.json").write_text(json.dumps({
                "version": 1,
                "queue": [{"id": 1, "url": about_url,
                           "payload": dict(queue_payload, url=about_url,
                                           include="["),
                           "action": "download"}],
                "paused": None, "current": None,
            }), encoding="utf-8")
            bad_app = webui_module.App(str(bad_root))
            bad_error = ""
            try:
                bad_app.start_queue()
            except (ValueError, re.error) as exc:
                bad_error = str(exc)
            bad_after = bad_app.status()
            if not check("A queued address stays in the queue when it cannot start",
                         bool(bad_error)
                         and len(bad_after.get("queue") or []) == 1
                         and bad_after.get("running") is False,
                         repr(bad_after)[:240]):
                failures.append("queue start failure")
            move_old = tmp / "ui-queue-move-old"
            move_new = tmp / "ui-queue-move-new"
            move_old.mkdir()
            move_new.mkdir()
            (move_old / ".sitegrab-queue.json").write_text(json.dumps({
                "version": 1,
                "queue": [{"id": 1, "url": about_url,
                           "payload": dict(queue_payload, url=about_url),
                           "action": "download"}],
                "paused": None, "current": None,
            }), encoding="utf-8")
            move_app = webui_module.App(str(move_old))
            move_app._choose_path = lambda prompt: str(move_new)
            move_app.choose_folder()
            if not check("Changing the save folder moves the queue file",
                         not (move_old / ".sitegrab-queue.json").exists()
                         and (move_new / ".sitegrab-queue.json").is_file()
                         and len(move_app.status().get("queue") or []) == 1,
                         repr(move_app.status().get("queue"))[:200]):
                failures.append("queue move folder")
            idle_root = tmp / "ui-queue-idle"
            idle_root.mkdir()
            (idle_root / ".sitegrab-queue.json").write_text(json.dumps({
                "version": 1,
                "queue": [{"id": 1, "url": about_url,
                           "payload": dict(queue_payload, url=about_url),
                           "action": "download"}],
                "paused": None, "current": None,
            }), encoding="utf-8")
            idle_app = webui_module.App(str(idle_root))
            idle_before = idle_app.status()
            idle_started = idle_app.start_queue()
            if idle_app.thread is not None:
                idle_app.thread.join(timeout=20)
            idle_after = idle_app.status()
            if not check("Start queue runs waiting addresses after a restart",
                         idle_before.get("paused") is False
                         and len(idle_before.get("queue") or []) == 1
                         and idle_started.get("started") is True
                         and (idle_root / paths_module.site_key(about_url)
                              / "about" / "index.html").is_file()
                         and not idle_after.get("queue"),
                         repr(idle_after)[:240]):
                failures.append("queue start")
            feature_url = "https://feature.example/"
            feature_root = tmp / "ui-downloads"
            feature_site = feature_root / "feature-site"
            (feature_site / "about").mkdir(parents=True, exist_ok=True)
            (feature_site / "index.html").write_text("<h1>Feature home</h1>\n",
                                                      encoding="utf-8")
            (feature_site / "about" / "index.html").write_text(
                "<h1>Feature about</h1>\n", encoding="utf-8")
            (feature_site / ".sitegrab").write_text(json.dumps({
                "url": feature_url, "start": "index.html", "paths": {},
            }), encoding="utf-8")
            status, ui_recent_features = ui_call("/api/recent")
            feature_entry = next((item for item in ui_recent_features.get("sites") or []
                                  if item.get("name") == "feature-site"), {})
            if not check("saved site details include address, start choices and update defaults",
                         status == 200
                         and feature_entry.get("url") == feature_url
                         and feature_entry.get("start") == "index.html"
                         and feature_entry.get("start_choices")
                         == ["index.html", "about/index.html"]
                         and (feature_entry.get("update") or {}).get("depth") == 5
                         and (feature_entry.get("update") or {}).get("pages") == 500
                         and (feature_entry.get("update") or {}).get("selected_pages") == [],
                         repr(feature_entry)[:260]):
                failures.append("saved site details")
            status, ui_start_choice = ui_call("/api/recent/start", {
                "name": "feature-site", "start": "about/index.html",
            })
            feature_after_start = next(
                (item for item in ui_call("/api/recent")[1].get("sites") or []
                 if item.get("name") == "feature-site"), {})
            if not check("saved site start page choice is saved and used by Open",
                         status == 200
                         and (ui_start_choice.get("site") or {}).get("start") == "about/index.html"
                         and feature_after_start.get("start") == "about/index.html"
                         and str(feature_after_start.get("start_file") or "").endswith(
                             "about/index.html")
                         and json.loads((feature_site / ".sitegrab").read_text(
                             encoding="utf-8")).get("preferred_start") == "about/index.html",
                         repr((ui_start_choice, feature_after_start))[:240]):
                failures.append("saved site start")
            status_bad_start, _bad_start = ui_call("/api/recent/start", {
                "name": "feature-site", "start": "../outside.html",
            })
            status_missing_start, _missing_start = ui_call("/api/recent/start", {
                "name": "feature-site", "start": "missing.html",
            })
            if not check("saved site start page rejects unsafe or missing pages",
                         status_bad_start == 400 and status_missing_start == 400,
                         "%s %s" % (status_bad_start, status_missing_start)):
                failures.append("saved site start validation")
            update_payload = {
                "name": "feature-site",
                "update": {"depth": 2, "pages": 12, "render_js": True,
                           "render_scroll": False, "include": "", "exclude": "",
                           "selected_pages": [feature_url + "about/"]},
            }
            status, ui_saved_update = ui_call("/api/recent/update-settings",
                                              update_payload)
            feature_marker = json.loads((feature_site / ".sitegrab").read_text(
                encoding="utf-8"))
            feature_after_update = next(
                (item for item in ui_call("/api/recent")[1].get("sites") or []
                 if item.get("name") == "feature-site"), {})
            if not check("next update settings are saved on the saved site",
                         status == 200
                         and (ui_saved_update.get("update") or {}).get("depth") == 2
                         and (ui_saved_update.get("update") or {}).get("pages") == 12
                         and (ui_saved_update.get("update") or {}).get("selected_pages")
                         == [feature_url + "about/"]
                         and feature_marker.get("update", {}).get("depth") == 2
                         and (feature_after_update.get("update") or {}).get("pages") == 12
                         and (feature_after_update.get("update") or {}).get("selected_pages")
                         == [feature_url + "about/"],
                         repr((ui_saved_update, feature_after_update))[:260]):
                failures.append("next update settings")
            status_bad_update, _bad_update = ui_call(
                "/api/recent/update-settings",
                {"name": "feature-site", "update": {"include": "["}})
            status_bad_page, _bad_page = ui_call(
                "/api/recent/update-settings",
                {"name": "feature-site", "update": {
                    "selected_pages": ["https://other.example/page"]}})
            if not check("next update settings reject bad filters and other sites",
                         status_bad_update == 400 and status_bad_page == 400,
                         "%s %s" % (status_bad_update, status_bad_page)):
                failures.append("next update validation")
            update_calls = []
            real_add_to_queue = ui_app.add_to_queue
            ui_app.add_to_queue = (
                lambda payload: update_calls.append(payload)
                or {"ok": True, "id": 77, "url": payload.get("url"), "started": True})
            try:
                status, ui_update_now = ui_call("/api/recent/update",
                                                {"name": "feature-site"})
            finally:
                ui_app.add_to_queue = real_add_to_queue
            if not check("saved site Update uses the next update settings",
                         status == 200
                         and ui_update_now.get("started") is True
                         and len(update_calls) == 1
                         and update_calls[0].get("url") == feature_url
                         and update_calls[0].get("depth") == 2
                         and update_calls[0].get("pages") == 12
                         and update_calls[0].get("render_js") is True
                         and update_calls[0].get("selected_pages") == [feature_url + "about/"],
                         repr((ui_update_now, update_calls))[:260]):
                failures.append("saved site update dispatch")
            kept_settings = paths_module.marker_settings(feature_marker)
            if not check("site markers keep next update settings and start choice",
                         (kept_settings.get("update") or {}).get("depth") == 2
                         and kept_settings.get("preferred_start") == "about/index.html"
                         and kept_settings.get("update", {}).get("selected_pages")
                         == [feature_url + "about/"],
                         repr(kept_settings)[:220]):
                failures.append("marker settings keep")
            status, ui_feature_profile = ui_call("/api/servers/save", {
                "name": "Feature server", "template": "files", "mode": "files",
                "folder": str(feature_site), "port": "0", "start": "about/index.html",
                "spa": "no", "read_only": "no", "cookies": "", "target": "",
                "command": "", "file": "", "site": "feature-site",
            })
            feature_profile_file = (ui_feature_profile.get("saved") or {}).get("file") or ""
            status, ui_profile_start = ui_call("/api/recent/start", {
                "name": "feature-site", "start": "index.html",
            })
            profile_after_start = next(
                (item for item in ui_call("/api/servers")[1].get("servers") or []
                 if item.get("file") == feature_profile_file), {})
            recent_after_profile_start = next(
                (item for item in ui_call("/api/recent")[1].get("sites") or []
                 if item.get("name") == "feature-site"), {})
            feature_marker_after_start = json.loads((feature_site / ".sitegrab").read_text(
                encoding="utf-8"))
            if not check("Opening start page and linked server profile use one start page",
                         status == 200 and bool(feature_profile_file)
                         and (ui_feature_profile.get("site") or {}).get("start")
                         == "about/index.html"
                         and profile_after_start.get("start") == "index.html"
                         and recent_after_profile_start.get("start") == "index.html"
                         and str(recent_after_profile_start.get("start_file") or "").endswith(
                             "index.html")
                         and feature_marker_after_start.get("preferred_start") == "index.html",
                         repr((ui_profile_start, profile_after_start,
                               recent_after_profile_start))[:280]):
                failures.append("linked start page sync")
            # A legacy profile start page stays the one start page until changed.
            legacy_marker = json.loads((feature_site / ".sitegrab").read_text(
                encoding="utf-8"))
            legacy_marker["start"] = "about/index.html"
            legacy_marker.pop("preferred_start", None)
            (feature_site / ".sitegrab").write_text(json.dumps(legacy_marker),
                                                    encoding="utf-8")
            legacy_site = next(
                (item for item in ui_call("/api/recent")[1].get("sites") or []
                 if item.get("name") == "feature-site"), {})
            if not check("linked server start page wins for an older saved site",
                         legacy_site.get("start") == "index.html"
                         and str(legacy_site.get("start_file") or "").endswith("index.html"),
                         repr(legacy_site)[:240]):
                failures.append("legacy linked start")
            ui_call("/api/servers/delete", {"file": feature_profile_file})
            # The built-in viewer reports and stops from Opening when no profile is linked.
            viewer_site = feature_root / "viewer-site"
            viewer_site.mkdir(exist_ok=True)
            (viewer_site / "index.html").write_text("<h1>Viewer</h1>\n",
                                                    encoding="utf-8")
            (viewer_site / ".sitegrab").write_text(json.dumps({
                "url": "https://viewer.example/", "start": "index.html", "paths": {},
            }), encoding="utf-8")
            real_ui_open_url = webui_module.open_url
            webui_module.open_url = lambda url: True
            try:
                status, ui_viewer_open = ui_call("/api/open", {
                    "target": "site-path", "path": str(viewer_site),
                    "start": str(viewer_site / "index.html"), "relay": False,
                })
                viewer_recent = next(
                    (item for item in ui_call("/api/recent")[1].get("sites") or []
                     if item.get("name") == "viewer-site"), {})
                stop_status, ui_viewer_stopped = ui_call(
                    "/api/recent/stop-viewer", {"name": "viewer-site"})
                viewer_recent_stopped = next(
                    (item for item in ui_call("/api/recent")[1].get("sites") or []
                     if item.get("name") == "viewer-site"), {})
            finally:
                webui_module.open_url = real_ui_open_url
            if not check("built-in viewer shows as running and can be stopped from Opening",
                         status == 200 and ui_viewer_open.get("ok") is True
                         and viewer_recent.get("viewer_running") is True
                         and stop_status == 200
                         and ui_viewer_stopped.get("stopped") == 1
                         and viewer_recent_stopped.get("viewer_running") is False,
                         repr((ui_viewer_open, viewer_recent,
                               ui_viewer_stopped))[:280]):
                failures.append("built-in viewer status")
            status, prefs_initial = ui_call("/api/preferences")
            default_prefs = prefs_initial.get("preferences") or {}
            if not check("app preferences start with safe defaults",
                         status == 200
                         and default_prefs.get("appearance") == {"theme": "system", "text_size": "medium"}
                         and default_prefs.get("default_browser") == "system"
                         and default_prefs.get("chrome_path") == ""
                         and (default_prefs.get("download_options") or {}).get("depth") == 5
                         and prefs_initial.get("folder") == ui_app.out_root,
                         repr(prefs_initial)[:260]):
                failures.append("app preferences defaults")
            prefs_folder = tmp / "ui-prefs-folder"
            prefs_folder.mkdir()
            chrome_pref = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            status, prefs_saved = ui_call("/api/preferences", {
                "download_options": {"depth": 7, "pages": 40, "threads": 5,
                                     "wait": 0.5, "render_js": False,
                                     "render_scroll": True, "external": True,
                                     "overwrite": True, "sitemap": False,
                                     "ignore_robots": True,
                                     "cookies": "/tmp/cookies.json",
                                     "user_agent": "SiteGrab Test",
                                     "include": "/docs/", "exclude": "/tag/"},
                "appearance": {"theme": "dark", "text_size": "large"},
                "default_browser": "chrome",
                "chrome_path": chrome_pref,
                "default_folder": str(prefs_folder),
            })
            saved_prefs = prefs_saved.get("preferences") or {}
            prefs_file = preferences_module.load(str(tmp / "ui-preferences.json"))
            saved_options = saved_prefs.get("download_options") or {}
            live_copy_calls = []
            real_readonly_copy = webui_module.livecopy.save_readonly_copy
            webui_module.livecopy.save_readonly_copy = (
                lambda target, out_root, cookies_file="", **kwargs:
                live_copy_calls.append((target, out_root, cookies_file, kwargs))
                or {"ok": True})
            browser_calls = []
            real_find_browser = webui_module.render.find_browser
            webui_module.render.find_browser = (
                lambda explicit="": browser_calls.append(explicit) or "")
            try:
                ui_app.save_live_copy({"target": "https://example.com/"})
                ui_app._job_parts({"url": "https://example.com/", "render_js": True})
            finally:
                webui_module.livecopy.save_readonly_copy = real_readonly_copy
                webui_module.render.find_browser = real_find_browser
            if not check("app preferences save and apply shared defaults",
                         status == 200
                         and saved_options.get("depth") == 7
                         and saved_options.get("pages") == 40
                         and saved_options.get("threads") == 5
                         and saved_options.get("wait") == 0.5
                         and saved_options.get("render_js") is False
                         and saved_options.get("render_scroll") is False
                         and saved_options.get("external") is True
                         and saved_options.get("overwrite") is True
                         and saved_options.get("sitemap") is False
                         and saved_options.get("ignore_robots") is True
                         and saved_options.get("cookies") == "/tmp/cookies.json"
                         and saved_options.get("user_agent") == "SiteGrab Test"
                         and saved_options.get("include") == "/docs/"
                         and saved_options.get("exclude") == "/tag/"
                         and (saved_prefs.get("appearance") or {}).get("theme") == "dark"
                         and (saved_prefs.get("appearance") or {}).get("text_size") == "large"
                         and saved_prefs.get("default_browser") == "chrome"
                         and saved_prefs.get("chrome_path") == chrome_pref
                         and Path(prefs_saved.get("folder") or "") == prefs_folder
                         and Path(ui_app.out_root) == prefs_folder
                         and prefs_file.get("appearance", {}).get("text_size") == "large",
                         repr(prefs_saved)[:280]):
                failures.append("app preferences save")
            if not check("saved Chrome location is used for rendering and live copy",
                         len(live_copy_calls) == 1
                         and live_copy_calls[0][3].get("browser") == chrome_pref
                         and browser_calls == [chrome_pref]
                         and "saved Chrome location" in ui_app.render_note,
                         repr((live_copy_calls, browser_calls, ui_app.render_note))[:280]):
                failures.append("Chrome location preference")
            status, prefs_reset = ui_call("/api/preferences", {"reset": True})
            reset_prefs = prefs_reset.get("preferences") or {}
            if not check("Restore defaults resets app preferences but keeps sites and servers",
                         status == 200
                         and reset_prefs.get("appearance") == {"theme": "system", "text_size": "medium"}
                         and reset_prefs.get("default_browser") == "system"
                         and reset_prefs.get("chrome_path") == ""
                         and (reset_prefs.get("download_options") or {}).get("depth") == 5
                         and Path(prefs_reset.get("folder") or "") == feature_root
                         and feature_site.is_dir(),
                         repr(prefs_reset)[:260]):
                failures.append("app preferences reset")
            status, ui_saved = ui_call("/api/servers/save", {
                "name": "UI server", "template": "files", "mode": "files",
                "folder": str(ui_site), "port": "0", "start": "index.html",
                "spa": "no", "read_only": "no", "cookies": "", "target": "",
                "command": "", "file": "",
            })
            ui_file = (ui_saved.get("saved") or {}).get("file")
            if not check("server panel saves a profile", status == 200 and bool(ui_file),
                         repr(ui_saved)[:200]):
                failures.append("server panel save")
            if ui_file:
                status, ui_started = ui_call("/api/servers/start", {"file": ui_file})
                ui_url = (ui_started.get("server") or {}).get("url") or ""
                if not check("server panel starts a profile",
                             status == 200 and ui_url.startswith("http://127.0.0.1:"),
                             repr(ui_started)[:200]):
                    failures.append("server panel start")
                if ui_url:
                    with urllib.request.urlopen(ui_url, timeout=10) as response:
                        ui_body = response.read()
                    if not check("server panel serves the page",
                                 b"UI home" in ui_body, ui_body[:120]):
                        failures.append("server panel page serve")
                ui_call("/api/servers/stop", {"file": ui_file})
                status, ui_removed = ui_call("/api/servers/delete", {"file": ui_file})
                if not check("server panel removes a profile",
                             status == 200 and not any(
                                 item.get("file") == ui_file
                                 for item in ui_removed.get("servers") or [])):
                    failures.append("server panel remove")
        finally:
            ui_server.shutdown()
            ui_server.server_close()
            ui_app.close_viewers()

        print("\nSaved site Settings")
        link_root = tmp / "site-settings-root"
        link_site = link_root / "shop"
        link_site.mkdir(parents=True)
        (link_site / "index.html").write_text("<h1>Saved home</h1>\n", encoding="utf-8")
        (link_site / "custom.html").write_text("<h1>Configured start</h1>\n",
                                               encoding="utf-8")
        (link_site / ".sitegrab").write_text(json.dumps({
            "url": "https://shop.example/", "start": "index.html", "paths": {},
        }), encoding="utf-8")
        link_app = webui_module.App(str(link_root))
        link_app.servers = servers_module.ServerManager(
            str(tmp / "site-settings-profiles"))
        before_site = next((item for item in link_app.recent().get("sites") or []
                            if item.get("name") == "shop"), {})
        if not check("recent site has no server before Settings",
                     bool(before_site) and not before_site.get("server_file"),
                     repr(before_site)[:200]):
            failures.append("site settings initial")
        link_fields = {
            "name": "Shop server", "template": "spa", "mode": "files",
            "folder": str(link_site), "port": "0", "start": "custom.html",
            "spa": "yes", "read_only": "no", "cookies": "", "target": "",
            "command": "", "file": "", "site": "shop",
        }
        link_saved = link_app.save_server(link_fields)
        link_file = (link_saved.get("saved") or {}).get("file") or ""
        link_marker = json.loads((link_site / ".sitegrab").read_text("utf-8"))
        link_after = next((item for item in link_app.recent().get("sites") or []
                           if item.get("name") == "shop"), {})
        link_profile = next((item for item in link_saved.get("servers") or []
                             if item.get("file") == link_file), {})
        if not check("Settings links a profile to its saved site",
                     bool(link_file) and link_marker.get("server") == link_file
                     and link_after.get("server_file") == link_file
                     and link_after.get("server_name") == "Shop server"
                     and link_profile.get("folder") == str(link_site)
                     and link_profile.get("start") == "custom.html"
                     and link_profile.get("template") == "spa",
                     repr(link_after)[:200]):
            failures.append("site settings link")
        opened_urls = []
        real_server_open = servers_module.open_url
        servers_module.open_url = lambda url: opened_urls.append(url) or True
        try:
            link_open = link_app.open_target({
                "target": "site-path", "path": str(link_site),
                "start": str(link_site / "index.html"), "relay": False,
            })
            link_status = link_app.servers_status()
            link_app.save_server(dict(link_fields, file=link_file,
                                      name="Shop edited", template="files",
                                      mode="files", start="index.html", spa="no"))
            link_reopen = link_app.open_target({
                "target": "site-path", "path": str(link_site),
                "start": str(link_site / "index.html"), "relay": False,
            })
            link_status_two = link_app.servers_status()
        finally:
            servers_module.open_url = real_server_open
            link_app.close_viewers()
        running = next((item for item in link_status.get("servers") or []
                        if item.get("file") == link_file), {})
        reopened = next((item for item in link_status_two.get("servers") or []
                         if item.get("file") == link_file), {})
        if not check("Open uses the server profile linked to the saved site",
                     link_open.get("server") == link_file
                     and running.get("running") is True
                     and running.get("status") == "Running on this Mac"
                     and len(opened_urls) >= 2
                     and opened_urls[0] == link_open.get("url")
                     and opened_urls[0].startswith("http://127.0.0.1:")
                     and opened_urls[0].endswith("/custom.html"),
                     repr((link_open, opened_urls))[:240]):
            failures.append("site settings open")
        if not check("Open restarts a running profile after Settings changes",
                     link_reopen.get("server") == link_file
                     and opened_urls[-1].endswith("/index.html")
                     and reopened.get("running") is True
                     and reopened.get("url") == opened_urls[-1],
                     repr((link_reopen, reopened, opened_urls))[:240]):
            failures.append("site settings running edit")
        second_fields = dict(link_fields, name="Shop second", template="files",
                             mode="files", start="index.html", spa="no")
        second_saved = link_app.save_server(second_fields)
        second_file = (second_saved.get("saved") or {}).get("file") or ""
        switched = next((item for item in link_app.recent().get("sites") or []
                         if item.get("name") == "shop"), {})
        if not check("Saving Settings again selects the new configuration",
                     bool(second_file) and second_file != link_file
                     and switched.get("server_file") == second_file
                     and switched.get("server_name") == "Shop second",
                     repr(switched)[:200]):
            failures.append("site settings switch")
        selected = link_app.select_site_server({"site": "shop", "file": link_file})
        selected_site = next((item for item in link_app.recent().get("sites") or []
                              if item.get("name") == "shop"), {})
        if not check("Settings can pick one of several profiles for a site",
                     selected.get("site", {}).get("linked") is True
                     and selected.get("site", {}).get("server_file") == link_file
                     and selected_site.get("server_file") == link_file,
                     repr(selected.get("site"))[:200]):
            failures.append("site settings pick")
        live_root_site = link_root / "shop-live"
        live_root_site.mkdir()
        (live_root_site / "index.html").write_text("<h1>Live home</h1>\n",
                                                    encoding="utf-8")
        (live_root_site / ".sitegrab").write_text(json.dumps({
            "url": "https://live.example/app/", "start": "index.html", "paths": {},
        }), encoding="utf-8")
        live_saved = link_app.save_server({
            "name": "Live shop", "template": "live-only", "mode": "open",
            "folder": str(live_root_site), "port": "0", "start": "",
            "spa": "no", "read_only": "no", "cookies": "",
            "target": "https://live.example/app/", "command": "",
            "file": "", "site": "shop-live",
        })
        live_file = (live_saved.get("saved") or {}).get("file") or ""
        live_recent = next((item for item in link_app.recent().get("sites") or []
                            if item.get("name") == "shop-live"), {})
        live_urls = []
        servers_module.open_url = lambda url: live_urls.append(url) or True
        try:
            live_open = link_app.open_target({
                "target": "site-path", "path": str(live_root_site),
                "start": "", "relay": False,
            })
        finally:
            servers_module.open_url = real_server_open
        if not check("Live site only Settings links and Open uses the live address",
                     bool(live_file)
                     and live_saved.get("site", {}).get("linked") is True
                     and live_recent.get("server_file") == live_file
                     and live_open.get("server") == live_file
                     and live_urls == ["https://live.example/app/"],
                     repr((live_open, live_urls, live_recent))[:240]):
            failures.append("site settings live only")
        conn_root = tmp / "connection-root"
        conn_site = conn_root / "conn-shop"
        conn_site.mkdir(parents=True)
        (conn_site / "index.html").write_text("<h1>Conn home</h1>\n", encoding="utf-8")
        (conn_site / ".sitegrab").write_text(json.dumps({
            "url": "https://conn.example/", "start": "index.html", "paths": {},
        }), encoding="utf-8")
        conn_other = conn_root / "conn-other"
        conn_other.mkdir()
        (conn_other / "index.html").write_text("<h1>Other home</h1>\n", encoding="utf-8")
        (conn_other / ".sitegrab").write_text(json.dumps({
            "url": "https://other.example/", "start": "index.html", "paths": {},
        }), encoding="utf-8")
        conn_app = webui_module.App(str(conn_root))
        conn_app.servers = servers_module.ServerManager(str(tmp / "connection-profiles"))
        conn_saved = conn_app.save_server({
            "name": "Conn shop", "template": "files", "mode": "files",
            "folder": str(conn_site), "port": "0", "start": "index.html",
            "spa": "no", "read_only": "no", "cookies": "", "target": "",
            "command": "", "file": "", "site": "conn-shop",
        })
        conn_file = (conn_saved.get("saved") or {}).get("file") or ""
        conn_default = next((item for item in conn_app.recent().get("sites") or []
                             if item.get("name") == "conn-shop"), {})
        conn_app.set_site_connection({"name": "conn-shop", "connection": "relay"})
        conn_recent = {item.get("name"): item
                       for item in conn_app.recent().get("sites") or []}
        conn_profile_relay = next(
            (item for item in conn_app.servers_status().get("servers") or []
             if item.get("file") == conn_file), {})
        conn_urls = []
        servers_module.open_url = lambda url: conn_urls.append(url) or True
        try:
            conn_open = conn_app.open_target({
                "target": "site-path", "path": str(conn_site),
                "start": "", "relay": False,
            })
            conn_relay_running = (conn_app.servers.running.get(conn_file) or {}).get("relay")
            conn_app.set_site_connection({"name": "conn-shop", "connection": "saved"})
            conn_profile_saved = next(
                (item for item in conn_app.servers_status().get("servers") or []
                 if item.get("file") == conn_file), {})
            conn_open_two = conn_app.open_target({
                "target": "site-path", "path": str(conn_site),
                "start": "", "relay": True,
            })
            conn_saved_running = (conn_app.servers.running.get(conn_file) or {}).get("relay")
        finally:
            servers_module.open_url = real_server_open
            conn_app.close_viewers()
        if not check("Saved site connection controls relay for a configured profile",
                     bool(conn_file)
                     and conn_default.get("connection") == "saved"
                     and (conn_recent.get("conn-shop") or {}).get("connection") == "relay"
                     and (conn_recent.get("conn-shop") or {}).get("relay") is True
                     and (conn_recent.get("conn-other") or {}).get("connection") == "saved"
                     and conn_profile_relay.get("mode") == "files"
                     and conn_profile_relay.get("template") == "files"
                     and conn_profile_saved.get("mode") == "files"
                     and conn_profile_saved.get("template") == "files"
                     and conn_open.get("server") == conn_file
                     and conn_relay_running is True
                     and conn_open_two.get("server") == conn_file
                     and conn_saved_running is False,
                     repr((conn_default, conn_recent, conn_profile_relay,
                           conn_profile_saved, conn_relay_running,
                           conn_saved_running))[:240]):
            failures.append("site connection profile relay")
        preserve_root = tmp / "connection-preserve-root"
        preserve_site = preserve_root / "relay-shop"
        preserve_site.mkdir(parents=True)
        (preserve_site / "index.html").write_text("<h1>Preserve relay</h1>\n",
                                                   encoding="utf-8")
        (preserve_site / ".sitegrab").write_text(json.dumps({
            "url": "https://origin.example/", "start": "index.html", "paths": {},
        }), encoding="utf-8")
        preserve_cookies = tmp / "preserve-relay-cookies.json"
        preserve_cookies.write_text(json.dumps({"cookies": [{
            "name": "sid", "value": "relay", "domain": "127.0.0.1",
            "path": "/",
        }]}), encoding="utf-8")
        seen_live = []

        class PreserveLiveServer(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                seen_live.append((self.path, self.headers.get("Cookie")))
                body = b'{"preserved": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        preserve_live = ThreadingHTTPServer(("127.0.0.1", 0),
                                           PreserveLiveServer)
        preserve_live.daemon_threads = True
        threading.Thread(target=preserve_live.serve_forever,
                         daemon=True).start()
        preserve_origin = "http://127.0.0.1:%d/" % preserve_live.server_address[1]
        preserve_cookie_data = json.dumps({"cookies": [{
            "name": "sid", "value": "relay", "domain": "127.0.0.1",
            "path": "/",
        }]})
        preserve_app = webui_module.App(str(preserve_root))
        preserve_app.servers = servers_module.ServerManager(
            str(tmp / "connection-preserve-profiles"))
        preserve = {}

        def preserve_get(port, path):
            try:
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d%s" % (port, path),
                        timeout=10) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as exc:
                return exc.code, b""

        def preserve_profile():
            return next((item for item in
                         preserve_app.servers_status().get("servers") or []
                         if item.get("file") == preserve.get("file")), {})

        try:
            preserve_saved = preserve_app.save_server({
                "name": "Relay shop", "template": "relay-auth", "mode": "relay",
                "folder": str(preserve_site), "port": "0",
                "start": "index.html", "spa": "no", "read_only": "no",
                "cookies": str(preserve_cookies), "target": preserve_origin,
                "command": "", "file": "", "site": "relay-shop",
            })
            preserve["file"] = (preserve_saved.get("saved") or {}).get("file") or ""
            preserve["off"] = preserve_app.set_site_connection(
                {"name": "relay-shop", "connection": "saved"})
            preserve["marker_off"] = json.loads(
                (preserve_site / ".sitegrab").read_text("utf-8"))
            preserve["profile_off"] = preserve_profile()
            servers_module.open_url = lambda url: True
            preserve_start_off = preserve_app.start_server({"file": preserve["file"]})
            off_entry = preserve_app.servers.running.get(preserve["file"]) or {}
            preserve["off_status"], _ = preserve_get(off_entry.get("port", 0),
                                                     "/live.json")
            preserve["start_off_running"] = bool(
                preserve_start_off.get("server", {}).get("running"))
            preserve["running_off"] = off_entry.get("relay")
            preserve_app.servers.stop(preserve["file"])
            # A missing cookies file must not block saved-files mode.
            preserve_cookies.unlink()
            preserve["profile_missing"] = preserve_profile()
            preserve_start_missing = preserve_app.start_server(
                {"file": preserve["file"]})
            preserve["missing_running"] = bool(
                preserve_start_missing.get("server", {}).get("running"))
            preserve_app.servers.stop(preserve["file"])
            preserve_cookies.write_text(preserve_cookie_data, encoding="utf-8")
            preserve["on"] = preserve_app.set_site_connection(
                {"name": "relay-shop", "connection": "relay"})
            preserve["marker_on"] = json.loads(
                (preserve_site / ".sitegrab").read_text("utf-8"))
            preserve["profile_on"] = preserve_profile()
            preserve_open_on = preserve_app.open_target({
                "target": "site-path", "path": str(preserve_site),
                "start": "", "relay": False,
            })
            on_entry = preserve_app.servers.running.get(preserve["file"]) or {}
            on_status, on_body = preserve_get(on_entry.get("port", 0),
                                              "/first.json")
            preserve["on_status"] = on_status
            preserve["on_body"] = on_body
            preserve["open_on"] = preserve_open_on
            preserve["running_on"] = on_entry.get("relay")
            preserve["seen_after_on"] = list(seen_live)
            # Changing the choice restarts a running server at once.
            preserve["off_running"] = preserve_app.set_site_connection(
                {"name": "relay-shop", "connection": "saved"})
            off_running_entry = preserve_app.servers.running.get(
                preserve["file"]) or {}
            preserve["off_running_relay"] = off_running_entry.get("relay")
            preserve["off_running_status"], _ = preserve_get(
                off_running_entry.get("port", 0), "/second.json")
            preserve["seen_after_off"] = list(seen_live)
            preserve["on_running"] = preserve_app.set_site_connection(
                {"name": "relay-shop", "connection": "relay"})
            on_running_entry = preserve_app.servers.running.get(
                preserve["file"]) or {}
            preserve["on_running_relay"] = on_running_entry.get("relay")
            preserve["on_running_status"], on_running_body = preserve_get(
                on_running_entry.get("port", 0), "/third.json")
            preserve["on_running_body"] = on_running_body
            preserve["seen_final"] = list(seen_live)
            preserve["profile_final"] = preserve_profile()
            preserve["marker_final"] = json.loads(
                (preserve_site / ".sitegrab").read_text("utf-8"))
        finally:
            servers_module.open_url = real_server_open
            preserve_app.close_viewers()
            preserve_live.shutdown()
            preserve_live.server_close()
        profile_off = preserve.get("profile_off") or {}
        profile_missing = preserve.get("profile_missing") or {}
        profile_on = preserve.get("profile_on") or {}
        profile_final = preserve.get("profile_final") or {}
        kept = (profile_off.get("mode") == "relay"
                and profile_off.get("template") == "relay-auth"
                and profile_off.get("target") == preserve_origin
                and profile_off.get("cookies") == str(preserve_cookies)
                and profile_missing.get("error") == ""
                and profile_on.get("target") == preserve_origin
                and profile_on.get("cookies") == str(preserve_cookies)
                and profile_final.get("target") == preserve_origin
                and profile_final.get("cookies") == str(preserve_cookies))
        if not check("Relay settings stay saved when the site relay is switched off and on",
                     bool(preserve.get("file")) and kept
                     and preserve.get("off", {}).get("site", {}).get("connection") == "saved"
                     and preserve.get("marker_off", {}).get("connection") == "saved"
                     and preserve.get("start_off_running") is True
                     and preserve.get("running_off") is False
                     and preserve.get("off_status") == 404
                     and preserve.get("missing_running") is True
                     and preserve.get("on", {}).get("site", {}).get("connection") == "relay"
                     and preserve.get("marker_on", {}).get("connection") == "relay"
                     and preserve.get("open_on", {}).get("server") == preserve.get("file")
                     and preserve.get("running_on") is True
                     and preserve.get("on_status") == 200
                     and b'"preserved": true' in (preserve.get("on_body") or b"")
                     and preserve.get("seen_after_on")
                     and preserve.get("seen_after_on")[-1] == ("/first.json", "sid=relay")
                     and preserve.get("off_running", {}).get("restarted") is True
                     and preserve.get("off_running_relay") is False
                     and preserve.get("off_running_status") == 404
                     and preserve.get("seen_after_off") == preserve.get("seen_after_on")
                     and preserve.get("on_running", {}).get("restarted") is True
                     and preserve.get("on_running_relay") is True
                     and preserve.get("on_running_status") == 200
                     and b'"preserved": true' in (preserve.get("on_running_body") or b"")
                     and preserve.get("seen_final", [])[-1] == ("/third.json", "sid=relay")
                     and preserve.get("marker_final", {}).get("connection") == "relay",
                     repr((profile_off, profile_missing.get("error"),
                           preserve.get("off_running_relay"),
                           preserve.get("off_running_status"),
                           preserve.get("seen_after_on"),
                           preserve.get("seen_after_off"),
                           preserve.get("seen_final")))[:320]):
            failures.append("site relay preserved settings")
        viewer_switch_root = tmp / "connection-viewer-switch-root"
        viewer_switch_site = viewer_switch_root / "viewer-shop"
        viewer_switch_site.mkdir(parents=True)
        (viewer_switch_site / "index.html").write_text("<h1>Viewer switch</h1>\n",
                                                       encoding="utf-8")
        (viewer_switch_site / ".sitegrab").write_text(json.dumps({
            "url": "https://viewer-switch.example/", "start": "index.html",
            "paths": {},
        }), encoding="utf-8")
        viewer_switch_app = webui_module.App(str(viewer_switch_root))
        viewer_switch_app.servers = servers_module.ServerManager(
            str(tmp / "connection-viewer-switch-profiles"))
        real_webui_open = webui_module.open_url
        webui_module.open_url = lambda url: True
        try:
            viewer_switch_app.set_site_connection(
                {"name": "viewer-shop", "connection": "relay"})
            viewer_switch_open = viewer_switch_app.open_target({
                "target": "site-path", "path": str(viewer_switch_site),
                "start": "",
            })
            viewer_keys_before = list(viewer_switch_app.viewers.keys())
            viewer_switch_off = viewer_switch_app.set_site_connection(
                {"name": "viewer-shop", "connection": "saved"})
            viewer_keys_after = list(viewer_switch_app.viewers.keys())
            viewer_switch_recent = next(
                (item for item in viewer_switch_app.recent().get("sites") or []
                 if item.get("name") == "viewer-shop"), {})
        finally:
            webui_module.open_url = real_webui_open
            viewer_switch_app.close_viewers()
        if not check("Built-in viewer stops when the relay choice changes",
                     viewer_switch_open.get("ok") is True
                     and len(viewer_keys_before) == 1
                     and viewer_keys_before[0][1] is True
                     and viewer_switch_off.get("stopped_viewer") is True
                     and viewer_keys_after == []
                     and viewer_switch_recent.get("connection") == "saved",
                     repr((viewer_keys_before, viewer_switch_off,
                           viewer_keys_after))[:240]):
            failures.append("built-in viewer relay switch")
        conn_no_url = conn_root / "conn-no-url"
        conn_no_url.mkdir()
        (conn_no_url / "index.html").write_text("<h1>No address</h1>\n",
                                                encoding="utf-8")
        no_url_conn = 0
        try:
            conn_app.set_site_connection({"name": "conn-no-url",
                                          "connection": "relay"})
        except ValueError as exc:
            no_url_conn = 1 if "no live address" in str(exc) else 0
        no_url_site = next((item for item in conn_app.recent().get("sites") or []
                            if item.get("name") == "conn-no-url"), {})
        if not check("relay on needs a saved site address",
                     no_url_conn == 1
                     and no_url_site.get("connection") == "saved"
                     and not (conn_no_url / ".sitegrab").exists(),
                     repr(no_url_site)[:240]):
            failures.append("site connection address needed")
        standalone_dir = tmp / "standalone-game"
        standalone_dir.mkdir()
        (standalone_dir / "index.html").write_text("<h1>Standalone</h1>\n",
                                                    encoding="utf-8")
        standalone_saved = link_app.save_server({
            "name": "Standalone game", "template": "files", "mode": "files",
            "folder": str(standalone_dir), "port": "0", "start": "index.html",
            "spa": "no", "read_only": "no", "cookies": "", "target": "",
            "command": "", "file": "",
        })
        link_listing = link_app.servers_status().get("servers") or []
        standalone_item = next(
            (item for item in link_listing
             if item.get("file") == (standalone_saved.get("saved") or {}).get("file")), {})
        link_recent_names = [item.get("name") for item in link_app.recent().get("sites") or []]
        if not check("Standalone profiles stay accessible and separate from saved sites",
                     any(item.get("file") == (standalone_saved.get("saved") or {}).get("file")
                         and item.get("folder") == str(standalone_dir)
                         for item in link_listing)
                     and standalone_item.get("status") == "Stopped"
                     and "standalone-game" not in link_recent_names
                     and "shop" in link_recent_names
                     and link_app.servers.profile_for_folder(
                         str(link_site),
                         webui_module._site_server_file(str(link_site))
                     ).get("file") == link_file,
                     repr(link_recent_names)[:200]):
            failures.append("standalone profile")
        marker_before = json.loads((link_site / ".sitegrab").read_text("utf-8")).get("server")
        mismatch = link_app.save_server({
            "name": "Elsewhere", "template": "files", "mode": "files",
            "folder": str(standalone_dir), "port": "0", "start": "index.html",
            "spa": "no", "read_only": "no", "cookies": "", "target": "",
            "command": "", "file": "", "site": "shop",
        })
        marker_after = json.loads((link_site / ".sitegrab").read_text("utf-8")).get("server")
        if not check("Settings save with another folder does not claim a link",
                     mismatch.get("site", {}).get("linked") is False
                     and marker_after == marker_before,
                     repr(mismatch.get("site"))[:200]):
            failures.append("site settings folder mismatch")

        print("\nSettings survive updates")
        link_app.set_site_connection({"name": "shop", "connection": "relay"})
        restart_app = webui_module.App(str(link_root))
        restart_app.servers = servers_module.ServerManager(
            str(tmp / "site-settings-profiles"))
        restart_sites = {item.get("name"): item
                         for item in restart_app.recent().get("sites") or []}
        restart_shop = restart_sites.get("shop") or {}
        opened_restart = []
        servers_module.open_url = lambda url: opened_restart.append(url) or True
        try:
            restart_open = restart_app.open_target({
                "target": "site-path", "path": str(link_site),
                "start": str(link_site / "index.html"),
            })
            restart_running = (restart_app.servers.running.get(link_file) or {}).get("relay")
        finally:
            servers_module.open_url = real_server_open
            restart_app.close_viewers()
        if not check("Settings survive an app restart",
                     restart_shop.get("connection") == "relay"
                     and restart_shop.get("server_file") == link_file
                     and restart_shop.get("server_name") == "Shop edited"
                     and restart_open.get("server") == link_file
                     and restart_running is True,
                     repr((restart_shop, restart_open, restart_running))[:240]):
            failures.append("settings restart")

        update_root = tmp / "settings-update-root"
        update_result, _ = crawl(url + "about/", update_root, 0, sitemap=False)
        update_site = Path(update_result.site_dir)
        update_rel = Path(update_result.start_file).relative_to(update_site).as_posix()
        update_app = webui_module.App(str(update_root))
        update_app.servers = servers_module.ServerManager(
            str(tmp / "settings-update-profiles"))
        update_saved = update_app.save_server({
            "name": "Update shop", "template": "files", "mode": "files",
            "folder": str(update_site), "port": "0", "start": update_rel,
            "spa": "no", "read_only": "no", "cookies": "", "target": "",
            "command": "", "file": "", "site": update_site.name,
        })
        update_file = (update_saved.get("saved") or {}).get("file") or ""
        update_app.set_site_connection({"name": update_site.name,
                                        "connection": "relay"})
        crawl(url + "about/", update_root, 0, overwrite=True, sitemap=False)
        update_marker = json.loads((update_site / ".sitegrab").read_text("utf-8"))
        update_recent = next((item for item in update_app.recent().get("sites") or []
                              if item.get("name") == update_site.name), {})
        if not check("Site update keeps server and connection settings",
                     bool(update_file)
                     and update_marker.get("server") == update_file
                     and update_marker.get("connection") == "relay"
                     and update_recent.get("server_file") == update_file
                     and update_recent.get("connection") == "relay",
                     repr((update_marker, update_recent))[:240]):
            failures.append("settings update marker")

        move_root = tmp / "settings-move-root"
        move_site = move_root / "moved-source"
        move_site.mkdir(parents=True)
        (move_site / "index.html").write_text("<h1>Move me</h1>\n", encoding="utf-8")
        (move_site / ".sitegrab").write_text(json.dumps({
            "url": "https://move.example/", "start": "index.html", "paths": {},
        }), encoding="utf-8")
        move_app = webui_module.App(str(move_root))
        move_app.servers = servers_module.ServerManager(str(tmp / "settings-move-profiles"))
        move_saved = move_app.save_server({
            "name": "Moved server", "template": "files", "mode": "files",
            "folder": str(move_site), "port": "0", "start": "index.html",
            "spa": "no", "read_only": "no", "cookies": "", "target": "",
            "command": "", "file": "", "site": "moved-source",
        })
        move_file = (move_saved.get("saved") or {}).get("file") or ""
        move_app.set_site_connection({"name": "moved-source", "connection": "relay"})
        moved_site = move_root / "moved-target"
        os.rename(str(move_site), str(moved_site))
        moved_recent = next((item for item in move_app.recent().get("sites") or []
                             if item.get("name") == "moved-target"), {})
        moved_profile = next((item for item in move_app.servers_status().get("servers") or []
                              if item.get("file") == move_file), {})
        move_urls = []
        servers_module.open_url = lambda url: move_urls.append(url) or True
        try:
            moved_open = move_app.open_target({
                "target": "site-path", "path": str(moved_site), "start": "",
            })
            moved_running = (move_app.servers.running.get(move_file) or {}).get("relay")
        finally:
            servers_module.open_url = real_server_open
            move_app.close_viewers()
        if not check("Settings stay linked after the saved site folder moves",
                     bool(move_file)
                     and moved_profile.get("folder") == str(moved_site)
                     and moved_recent.get("server_file") == move_file
                     and moved_recent.get("connection") == "relay"
                     and moved_open.get("server") == move_file
                     and moved_running is True,
                     repr((moved_profile, moved_recent, moved_open,
                           moved_running))[:240]):
            failures.append("settings moved site")
        moved_root = tmp / "settings-move-root-renamed"
        os.rename(str(move_root), str(moved_root))
        moved_root_app = webui_module.App(str(moved_root))
        moved_root_app.servers = servers_module.ServerManager(
            str(tmp / "settings-move-profiles"))
        moved_root_site = moved_root / "moved-target"
        moved_root_recent = next((item for item in moved_root_app.recent().get("sites") or []
                                  if item.get("name") == "moved-target"), {})
        moved_root_profile = next((item for item in moved_root_app.servers_status().get("servers") or []
                                   if item.get("file") == move_file), {})
        if not check("Settings stay linked after the download folder moves",
                     moved_root_profile.get("folder") == str(moved_root_site)
                     and moved_root_recent.get("server_file") == move_file
                     and moved_root_recent.get("connection") == "relay",
                     repr((moved_root_profile, moved_root_recent))[:240]):
            failures.append("settings moved root")

        legacy_root = tmp / "settings-legacy-root"
        legacy_site = legacy_root / "legacy-site"
        legacy_site.mkdir(parents=True)
        (legacy_site / "index.html").write_text("<h1>Legacy</h1>\n", encoding="utf-8")
        (legacy_site / ".sitegrab").write_text(json.dumps({
            "url": "https://legacy.example/", "start": "index.html",
            "date": "2020-01-01 00:00", "paths": {},
        }), encoding="utf-8")
        plain_site = legacy_root / "plain-site"
        plain_site.mkdir()
        (plain_site / "index.html").write_text("<h1>Plain</h1>\n", encoding="utf-8")
        legacy_app = webui_module.App(str(legacy_root))
        legacy_app.servers = servers_module.ServerManager(str(tmp / "settings-legacy-profiles"))
        legacy_sites = {item.get("name"): item
                        for item in legacy_app.recent().get("sites") or []}
        legacy_flags = []
        legacy_app._open_viewer = (
            lambda site_dir, start_file="", relay=False:
            legacy_flags.append(relay) or {"ok": True})
        try:
            legacy_app.open_target({"target": "site-path",
                                    "path": str(legacy_site), "start": ""})
            legacy_app.open_target({"target": "site-path",
                                    "path": str(plain_site), "start": ""})
        finally:
            del legacy_app._open_viewer
        if not check("Older saved sites open with saved files by default",
                     (legacy_sites.get("legacy-site") or {}).get("connection") == "saved"
                     and not (legacy_sites.get("legacy-site") or {}).get("server_file")
                     and (legacy_sites.get("plain-site") or {}).get("connection") == "saved"
                     and not (legacy_sites.get("plain-site") or {}).get("server_file")
                     and legacy_flags == [False, False],
                     repr((legacy_sites, legacy_flags))[:240]):
            failures.append("settings older sites")

        multi = AmbiguousProfileSite(tmp)
        multi_initial = multi.recent()
        multi_refused = multi.attempt(lambda: multi.app.open_target({
            "target": "site-path", "path": str(multi.site), "start": "",
        }))
        multi_profiles_before = multi.profiles()
        multi_marker_before = multi.marker()
        multi_start_error = multi.attempt(lambda: multi.app.set_site_start({
            "name": "multi-site", "start": "third.html"}))
        multi_conn_error = multi.attempt(lambda: multi.app.set_site_connection({
            "name": "multi-site", "connection": "relay"}))
        multi_save_error = multi.attempt(lambda: multi.app.save_server(dict(
            servers_module.profile_values(multi.first, start="third.html"),
            site="multi-site")))
        multi_new_error = multi.attempt(lambda: multi.app.save_server({
            "name": "Multi new", "template": "files", "mode": "files",
            "folder": str(multi.site), "port": "0", "start": "index.html",
            "spa": "no", "read_only": "no", "cookies": "", "target": "",
            "command": "", "file": "", "site": "multi-site",
        }))
        multi_move_error = multi.attempt(lambda: multi.app.save_server(dict(
            servers_module.profile_values(multi.first, folder=str(multi.other),
                                          start="third.html"),
            site="multi-site")))
        multi_profiles_after = multi.profiles()
        multi_marker_after = multi.marker()
        if not check("Several profiles need a selection before start page or connection changes",
                     "Choose one under Advanced" in multi_start_error
                     and "Choose one under Advanced" in multi_conn_error
                     and "Choose one under Advanced" in multi_save_error
                     and "Choose one under Advanced" in multi_new_error
                     and multi_profiles_after == multi_profiles_before
                     and multi_marker_after == multi_marker_before
                     and all(start != "third.html"
                             for _folder, start in multi_profiles_after.values()),
                     repr((multi_start_error, multi_conn_error, multi_save_error,
                           multi_new_error, multi_profiles_before,
                           multi_profiles_after, multi_marker_after))[:320]):
            failures.append("settings multiple profiles require selection")
        if not check("A matching profile cannot move without a selection",
                     "Choose one under Advanced" in multi_move_error
                     and multi_profiles_after == multi_profiles_before,
                     repr((multi_move_error, multi_profiles_before,
                           multi_profiles_after))[:280]):
            failures.append("settings matching profile move requires selection")
        multi_relay_calls = []
        real_multi_start = multi.manager.start
        multi.manager.start = (
            lambda file_name, relay=None:
            multi_relay_calls.append((file_name, relay))
            or {"file": file_name, "relay": relay})
        try:
            multi.app.start_server({"file": multi.first["file"]})
            webui_module._set_site_connection(str(multi.site), "relay")
            multi.app.start_server({"file": multi.first["file"]})
            webui_module._set_site_connection(str(multi.site), "saved")
            multi.app.start_server({"file": multi.second["file"]})
        finally:
            multi.manager.start = real_multi_start
            multi.write_marker(multi_marker_before)
        if not check("A profile start honors the site connection choice with ambiguous profiles",
                     multi_relay_calls == [(multi.first["file"], None),
                                           (multi.first["file"], True),
                                           (multi.second["file"], False)]
                     and multi.marker() == multi_marker_before,
                     repr((multi_relay_calls, multi.marker()))[:280]):
            failures.append("settings ambiguous profile start relay choice")
        multi_choice = multi.app.select_site_server(
            {"site": "multi-site", "file": multi.first["file"]})
        multi_selected = multi.recent()
        multi_urls = []
        servers_module.open_url = lambda url: multi_urls.append(url) or True
        try:
            multi_open = multi.app.open_target({
                "target": "site-path", "path": str(multi.site), "start": "",
            })
        finally:
            servers_module.open_url = real_server_open
            multi.app.close_viewers()
        if not check("Several existing profiles let the user choose one",
                     not multi_initial.get("server_file")
                     and multi_initial.get("server_ambiguous") is True
                     and multi_initial.get("server_choices") == 2
                     and "Several server profiles" in multi_refused
                     and multi_choice.get("site", {}).get("server_file") == multi.first["file"]
                     and multi_selected.get("server_file") == multi.first["file"]
                     and multi_selected.get("server_ambiguous") is False
                     and multi_open.get("server") == multi.first["file"]
                     and bool(multi_urls)
                     and multi_urls[-1].endswith("/index.html"),
                     repr((multi_initial, multi_refused, multi_choice.get("site"),
                           multi_selected, multi_open, multi_urls))[:240]):
            failures.append("settings multiple profiles")
        multi_start_saved = multi.app.set_site_start(
            {"name": "multi-site", "start": "third.html"})
        multi_starts_after = multi.starts()
        if not check("A selected profile accepts start page changes",
                     multi_start_saved.get("site", {}).get("start") == "third.html"
                     and multi_starts_after.get(multi.first["file"]) == "third.html"
                     and multi_starts_after.get(multi.second["file"]) == "other.html",
                     repr((multi_start_saved.get("site"),
                           multi_starts_after))[:240]):
            failures.append("settings selected profile start change")
        stale_marker = json.loads(multi.marker())
        stale_marker["server"] = "missing.server"
        multi.write_marker(json.dumps(stale_marker))
        stale_starts_before = multi.starts()
        stale_error = multi.attempt(lambda: multi.app.set_site_start({
            "name": "multi-site", "start": "index.html"}))
        stale_starts_after = multi.starts()
        stale_marker_after = json.loads(multi.marker())
        stale_site = multi.recent()
        if not check("A stale server choice still requires a profile selection",
                     "Choose one under Advanced" in stale_error
                     and stale_site.get("server_ambiguous") is True
                     and stale_starts_after == stale_starts_before
                     and stale_marker_after.get("server") == "missing.server"
                     and stale_marker_after.get("preferred_start") == "third.html",
                     repr((stale_error, stale_site, stale_starts_before,
                           stale_starts_after, stale_marker_after))[:280]):
            failures.append("settings stale profile selection")

        print("\nChrome render default")
        failures.extend(render_mode_checks.run(tmp, check))

        print("\nMac app")
        if sys.platform == "darwin":
            failures.extend(macapp_checks.run(tmp, check))
        print("\nRelease copies")
        failures.extend(release_checks.run(ROOT, check))

        print("\nTLS certificates")
        failures.extend(tls_checks.run(tmp, check))

    finally:
        server.shutdown()
        server.server_close()
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if failures:
        print("FAILED: %d check(s)" % len(failures))
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
