"""Read sitemap XML, and plain-text sitemaps.

The crawler fetches a sitemap and gives the text to ``entries``. This
module only reads; it never opens a connection.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET


def _local_name(tag):
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].lower()


def _child_loc(node):
    """The <loc> text of one <url> or <sitemap> node. Image locs are ignored."""
    for child in node:
        if _local_name(child.tag) == "loc":
            value = (child.text or "").strip()
            if value:
                return value
    return ""


def entries(text):
    """Return (kind, addresses) for a sitemap.

    kind is 'urlset' for page addresses, 'index' for child sitemaps, or
    'bad'. A byte-order mark is removed first, because many sitemaps
    start with one.
    """
    text = (text or "").lstrip("\ufeff \t\r\n")
    if not text:
        return "bad", []
    if not text.startswith("<"):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return "urlset", [line for line in lines
                          if line.lower().startswith(("http://", "https://"))]
    if "<!entity" in text.lower():
        return "bad", []  # never expand entities from a remote file
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        return "bad", []
    name = _local_name(root.tag)
    locs = []
    if name == "sitemapindex":
        for node in root:
            if _local_name(node.tag) == "sitemap":
                loc = _child_loc(node)
                if loc:
                    locs.append(loc)
        return "index", locs
    if name == "urlset":
        for node in root:
            if _local_name(node.tag) == "url":
                loc = _child_loc(node)
                if loc:
                    locs.append(loc)
        return "urlset", locs
    return "bad", []
