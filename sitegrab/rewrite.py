"""Find links in HTML and CSS, and replace them with local links.

HTML is edited in place: only the text of a link value changes, so the
rest of the page (scripts, styles, formatting) keeps its original form.
"""

from __future__ import annotations

import html
import json
import posixpath
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

from . import cssparse, interactive, jsparse

PAGE = "page"
ASSET = "asset"
CSS = "css"
BASE = "base"
CSS_CUSTOM = "css-custom"

# tag -> (attribute, link kind)
_TAG_ATTRS = {
    "a": (("href", PAGE),),
    "area": (("href", PAGE),),
    "img": (("src", ASSET), ("data-src", ASSET), ("data-original", ASSET),
            ("data-lazy-src", ASSET)),
    "script": (("src", ASSET), ("data-src", ASSET)),
    "source": (("src", ASSET), ("data-src", ASSET)),
    "video": (("src", ASSET), ("poster", ASSET), ("data-poster", ASSET),
              ("data-src", ASSET)),
    "audio": (("src", ASSET),),
    "track": (("src", ASSET),),
    "embed": (("src", ASSET),),
    "object": (("data", ASSET),),
    "input": (("src", ASSET),),
    "iframe": (("src", PAGE), ("data-src", PAGE)),
    "frame": (("src", PAGE),),
    "body": (("background", ASSET),),
    "table": (("background", ASSET),),
    "thead": (("background", ASSET),),
    "tbody": (("background", ASSET),),
    "tfoot": (("background", ASSET),),
    "tr": (("background", ASSET),),
    "td": (("background", ASSET),),
    "th": (("background", ASSET),),
}

# <link rel=...> values worth downloading. Other rels (canonical, next,
# preconnect) point at pages or origins and must stay unchanged.
_LINK_RELS = {
    "stylesheet", "icon", "shortcut", "apple-touch-icon",
    "apple-touch-icon-precomposed", "mask-icon", "manifest", "preload",
    "prefetch", "modulepreload",
}

_SRCSET_TAGS = {"img", "source"}

# Lazy-load attributes. Many pages set the real picture only when it comes
# into view, so the plain src can be empty or a small placeholder.
_LAZY_ASSET_ATTRS = {
    "data-bg", "data-background", "data-background-image", "data-bg-src",
    "data-image", "data-lazy", "data-lazy-bg", "data-lazy-image",
    "data-original", "data-original-src", "data-poster", "data-thumb",
}

_ATTR_RE = re.compile(
    r"""([^\s"'<>/=]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""",
    re.S,
)

_META_CHARSET_RE = re.compile(
    r"""(<meta[^>]*?charset\s*=\s*["']?)([A-Za-z0-9][A-Za-z0-9._-]*)""", re.I
)
_CSS_CHARSET_RE = re.compile(r"""^\s*@charset\s+["'][^"']*["']\s*;?""", re.I)

# Files that scripts use at run time: models, textures, data, fonts, media.
JS_ASSET_EXTS = set(jsparse.ASSET_EXTS)

_SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)
_FORM_TAG_RE = re.compile(r"<form\b[^>]*>", re.I | re.S)
_JS_STRING_RE = re.compile(r"""(['"`])((?:\\[^\n]|(?!\1)[^\\\n])*)\1""")
_GET_METHOD_RE = re.compile(r"""\bmethod\s*=\s*(['"]?)get\1(?=[\s/>])""", re.I)
_SCRIPT_URL_RE = re.compile(r"https?://[^\s\"'<>\\`]+")
_ATTR_VALUE_RE = re.compile(
    r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))""", re.S
)
class Ref:
    """One link in a document. start/end are offsets of the link text."""

    __slots__ = ("kind", "value", "start", "end", "escaped")

    def __init__(self, kind, value, start, end, escaped=True):
        self.kind = kind
        self.value = value
        self.start = start
        self.end = end
        self.escaped = escaped

    def __repr__(self):  # pragma: no cover - debugging helper
        return "Ref(%s, %r, %d, %d)" % (self.kind, self.value, self.start, self.end)


class HTMLScan:
    def __init__(self):
        self.refs = []  # type: list[Ref]
        self.base_value = None  # type: str | None


def _attr_span(match):
    for group in (2, 3, 4):
        if match.group(group) is not None:
            return match.start(group), match.end(group), match.group(group)
    return None


def _scan_srcset(value):
    """Parse 'a.png 1x, b.png 1.5x' and keep only the URL of each candidate."""
    if "data:" in value.lower():
        return []
    found = []
    position = 0
    for part in value.split(","):
        start = position
        position += len(part) + 1
        if not part.strip():
            continue
        lead = len(part) - len(part.lstrip())
        token = part.strip().split()[0]
        if token.lower().startswith(("javascript:", "#")):
            continue
        if "/" not in token and "." not in token:
            continue
        found.append(Ref(ASSET, token, start + lead, start + lead + len(token)))
    return found


class _Scanner(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.text = text
        self._line_starts = [0]
        for match in re.finditer(r"\n", text):
            self._line_starts.append(match.end())
        self.refs = []  # type: list[Ref]
        self.base_value = None
        self._in_style = False

    def _offset(self):
        line, col = self.getpos()
        index = line - 1
        if 0 <= index < len(self._line_starts):
            return self._line_starts[index] + col
        return 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        raw = self.get_starttag_text()
        if not raw:
            return
        offset = self._offset()
        attr_map = {}
        for name, value in attrs:
            attr_map[name.lower()] = value or ""

        if tag == "base":
            if "href" in attr_map:
                for match in _ATTR_RE.finditer(raw):
                    if match.group(1).lower() != "href":
                        continue
                    span = _attr_span(match)
                    if span is None:
                        break
                    start, end, value = span
                    self.base_value = value
                    self.refs.append(Ref(BASE, value, offset + start, offset + end))
                    break
            return

        if tag == "style":
            self._in_style = True

        wanted = dict(_TAG_ATTRS.get(tag, ()))
        if tag == "link":
            tokens = set(attr_map.get("rel", "").lower().split())
            if "stylesheet" in tokens and "href" in attr_map:
                wanted = {"href": CSS}
            elif tokens & _LINK_RELS and "href" in attr_map:
                wanted = {"href": ASSET}
            else:
                wanted = {}

        for match in _ATTR_RE.finditer(raw):
            name = match.group(1).lower()
            span = _attr_span(match)
            if span is None:
                continue
            start, end, value = span
            abs_start = offset + start
            abs_end = offset + end
            if name == "style":
                for item in scan_css_text(value, escaped=True):
                    self.refs.append(Ref(item.kind, item.value,
                                         abs_start + item.start, abs_start + item.end))
                continue
            if name in ("srcset", "data-srcset", "imagesrcset") and tag in _SRCSET_TAGS:
                for item in _scan_srcset(value):
                    self.refs.append(Ref(ASSET, item.value,
                                         abs_start + item.start, abs_start + item.end))
                continue
            if name in wanted:
                self.refs.append(Ref(wanted[name], value, abs_start, abs_end))
            elif name in _LAZY_ASSET_ATTRS and _looks_like_asset(value):
                self.refs.append(Ref(ASSET, value, abs_start, abs_end))

    def handle_endtag(self, tag):
        if tag.lower() == "style":
            self._in_style = False

    def handle_data(self, data):
        if not self._in_style or not data.strip():
            return
        offset = self._offset()
        for item in scan_css_text(data, escaped=False):
            self.refs.append(Ref(item.kind, item.value,
                                 offset + item.start, offset + item.end, escaped=False))


def scan_html(text):
    """Return every link in an HTML document, with its exact position."""
    scanner = _Scanner(text)
    try:
        scanner.feed(text)
        scanner.close()
    except Exception:
        pass
    result = HTMLScan()
    result.refs = sorted(scanner.refs, key=lambda ref: ref.start)
    result.base_value = scanner.base_value
    return result


def scan_css_text(text, escaped=False):
    """Return every file address in a piece of CSS.

    The CSS reader skips comments and plain strings. It reads url(),
    @import, image-set() and src() values only.
    """
    found = []
    for value, start, end, custom in cssparse.find_css_urls(text):
        found.append(Ref(CSS_CUSTOM if custom else ASSET, value, start, end,
                         escaped=escaped))
    return found


def _looks_like_asset(value):
    """True for a lazy attribute that holds a file path, not a setting."""
    value = (value or "").strip()
    if not value or len(value) > 2000:
        return False
    low = value.lower()
    if low.startswith(("#", "data:", "blob:", "javascript:", "mailto:", "tel:")):
        return False
    clean = low.split("?", 1)[0].split("#", 1)[0]
    return posixpath.splitext(clean)[1] in JS_ASSET_EXTS


def scan_css(text):
    return scan_css_text(text, escaped=False)


def rewrite_text(text, refs, resolve):
    """Replace each link with resolve(value, kind)'s answer.

    resolve returns None to keep the original link.
    """
    out = []
    last = 0
    for ref in refs:
        if ref.start < last or ref.end <= ref.start or ref.end > len(text):
            continue
        value = html.unescape(ref.value) if ref.escaped else ref.value
        replacement = resolve(value, ref.kind)
        if replacement is None:
            continue
        if ref.escaped:
            replacement = html.escape(replacement, quote=True)
        out.append(text[last:ref.start])
        out.append(replacement)
        last = ref.end
    out.append(text[last:])
    return "".join(out)


def rewrite_interactive(html_text, base_url, page_rel, endpoint, form_name=""):
    """Point exercise forms and inline AJAX calls at the local runner."""
    if not endpoint:
        return html_text
    local_url = interactive.local_run_url(page_rel)
    escaped = html.escape(local_url, quote=True)
    form_marker = re.compile(
        r"\b(?:name|id)\s*=\s*(['\"]?)%s\1" % re.escape(form_name or ""),
        re.I) if form_name else None

    def replace_form(match):
        tag = match.group(0)
        # A GET form sends no code body. Leave it as the page wrote it.
        if _GET_METHOD_RE.search(tag):
            return tag
        action_match = re.search(r"\baction\s*=", tag, re.I)
        if not action_match:
            if form_marker is None or not form_marker.search(tag):
                return tag
            close = tag.rfind(">")
            if close < 0:
                return tag
            add = ' action="%s" method="post"' % escaped
            return tag[:close] + add + tag[close:]

        replaced = [False]

        def replace_attribute(attribute):
            if attribute.group(1).lower() != "action":
                return attribute.group(0)
            span = _attr_span(attribute)
            if span is None:
                return attribute.group(0)
            value = attribute.group(2) if attribute.group(2) is not None else (
                attribute.group(3) if attribute.group(3) is not None
                else attribute.group(4))
            if not interactive.endpoint_matches(value, endpoint, base_url):
                return attribute.group(0)
            replaced[0] = True
            quote_char = '"' if attribute.group(2) is not None else (
                "'" if attribute.group(3) is not None else '"')
            return "%s=%s%s%s" % (attribute.group(1), quote_char, escaped,
                                   quote_char)

        new_tag = _ATTR_RE.sub(replace_attribute, tag)
        if replaced[0]:
            if re.search(r"\bmethod\s*=", new_tag, re.I):
                new_tag = re.sub(r"\bmethod\s*=\s*([\"']?)[^\s>\"']+\1",
                                 'method="post"', new_tag, count=1, flags=re.I)
            else:
                close = new_tag.rfind(">")
                if close >= 0:
                    new_tag = new_tag[:close] + ' method="post"' + new_tag[close:]
        return new_tag

    html_text = _FORM_TAG_RE.sub(replace_form, html_text)

    def replace_script(match):
        attrs = match.group(1) or ""
        body = match.group(2) or ""
        if "src" in attrs.lower():
            return match.group(0)

        def replace_string(string_match):
            value = string_match.group(2)
            if "${" in value:
                return string_match.group(0)
            if not interactive.endpoint_matches(value, endpoint, base_url):
                return string_match.group(0)
            return string_match.group(1) + local_url + string_match.group(1)

        return "<script%s>%s</script>" % (
            attrs, _JS_STRING_RE.sub(replace_string, body))

    return _SCRIPT_RE.sub(replace_script, html_text)


def rewrite_external_script(text, endpoints, base_url=""):
    """Point AJAX strings in a shared saved script at the local runner.

    CodingBat uses both ``/run`` and ``/runx``. A shared script can hold
    either one, so a known endpoint also matches its companion path.
    """
    if isinstance(endpoints, str):
        endpoints = (endpoints,)
    wanted = []
    for endpoint in endpoints:
        endpoint = (endpoint or "").strip()
        if not endpoint:
            continue
        if endpoint not in wanted:
            wanted.append(endpoint)
        if endpoint.rstrip("/") in interactive.RUN_ENDPOINTS:
            for other in interactive.RUN_ENDPOINTS:
                if other not in wanted:
                    wanted.append(other)
    if not wanted:
        return text
    local_url = interactive.generic_run_url()

    def replace_string(match):
        value = match.group(2)
        if "${" in value:
            return match.group(0)
        if not any(interactive.endpoint_matches(value, endpoint, base_url)
                   for endpoint in wanted):
            return match.group(0)
        return match.group(1) + local_url + match.group(1)

    return _JS_STRING_RE.sub(replace_string, text)


def ensure_html_charset(text):
    """Make the page say UTF-8, because files are always saved as UTF-8."""
    if _META_CHARSET_RE.search(text):
        return _META_CHARSET_RE.sub(lambda m: m.group(1) + "utf-8", text, count=1)
    if not text or text.isascii():
        return text
    head = re.search(r"<head\b[^>]*>", text, re.I)
    meta = '<meta charset="utf-8">'
    if head:
        return text[:head.end()] + meta + text[head.end():]
    return meta + text


def ensure_css_charset(text):
    if _CSS_CHARSET_RE.match(text):
        return _CSS_CHARSET_RE.sub('@charset "utf-8";', text, count=1)
    if text and not text.isascii():
        return '@charset "utf-8";\n' + text
    return text


def scan_js(text):
    """Return imports, asset strings, page addresses and folder strings."""
    return jsparse.find_script_urls(text)


def rewrite_urls(text, resolve):
    """Rewrite http(s) URLs in script text. resolve returns None to keep one."""
    def replace_url(match):
        raw = match.group(0)
        suffix = ""
        trimmed = raw
        while trimmed and trimmed[-1] in ".,;:!?)]}":
            suffix = trimmed[-1] + suffix
            trimmed = trimmed[:-1]
        replacement = resolve(trimmed) if trimmed else None
        return replacement + suffix if replacement else raw

    return _SCRIPT_URL_RE.sub(replace_url, text)


def strip_scripts(html_text):
    """Remove script elements from a saved page, and keep the DOM content."""
    return _SCRIPT_RE.sub("", html_text)


def rewrite_script_urls(html_text, resolve):
    """Rewrite http(s) URLs inside inline scripts. resolve returns None to keep one."""
    def replace_body(match):
        attrs = match.group(1) or ""
        body = match.group(2) or ""
        if "src" in attrs.lower():
            return match.group(0)
        return "<script%s>%s</script>" % (attrs, rewrite_urls(body, resolve))

    return _SCRIPT_RE.sub(replace_body, html_text)


def parse_import_map(text):
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    imports = data.get("imports") if isinstance(data, dict) else None
    if not isinstance(imports, dict):
        return {}
    return {str(key): str(value) for key, value in imports.items()
            if isinstance(value, str)}


def resolve_import(specifier, import_map):
    """Resolve a bare module name with an import map, or return None."""
    if not import_map:
        return None
    if specifier in import_map:
        return import_map[specifier]
    best = None
    for key, target in import_map.items():
        if key.endswith("/") and specifier.startswith(key):
            if best is None or len(key) > len(best[0]):
                best = (key, target)
    if best:
        return best[1] + specifier[len(best[0]):]
    return None


def scan_scripts(html_text):
    """Return (import_map, [(is_module, script_text), ...]) for inline scripts."""
    import_map = {}
    blocks = []
    for match in _SCRIPT_RE.finditer(html_text):
        attrs_text = match.group(1) or ""
        body = match.group(2) or ""
        attrs = {}
        for attribute in _ATTR_VALUE_RE.finditer(attrs_text):
            value = (attribute.group(2) if attribute.group(2) is not None
                     else attribute.group(3) if attribute.group(3) is not None
                     else attribute.group(4))
            attrs[attribute.group(1).lower()] = value or ""
        if "src" in attrs or not body.strip():
            continue
        kind = attrs.get("type", "").strip().lower()
        if kind == "importmap":
            import_map.update(parse_import_map(body))
        elif kind in ("", "module", "text/javascript", "application/javascript"):
            blocks.append((kind == "module", body))
    return import_map, blocks


_READONLY_STYLE = (
    "#sitegrab-readonly-banner{font:15px/1.4 -apple-system,BlinkMacSystemFont,"
    "'Segoe UI',Arial,sans-serif;background:#fff4ce;color:#3d2f00;"
    "border-bottom:1px solid #e0c56b;padding:10px 16px;margin:0;"
    "text-align:left;position:relative;z-index:2147483647}"
    "#sitegrab-readonly-banner a{color:inherit}"
    "a[data-sitegrab-readonly],area[data-sitegrab-readonly],"
    "form[data-sitegrab-readonly] [disabled],"
    "form[data-sitegrab-readonly] [readonly]{cursor:default!important}"
)
_READONLY_CONTROL_TYPES = {"submit", "reset", "image", "button", "file",
                           "checkbox", "radio", "range", "color"}


class _ReadonlyConverter(HTMLParser):
    """Rebuild HTML with scripts removed and controls kept readable but inert."""

    def __init__(self, source_url="", saved_at=""):
        super().__init__(convert_charrefs=True)
        self.source_url = str(source_url or "")
        self.saved_at = str(saved_at or "")
        self.out = []
        self.skip_depth = 0
        self.in_style = False
        self.head_done = False
        self.banner_done = False
        self.meta = '<meta name="sitegrab-readonly" content="true">'
        self.style = '<style id="sitegrab-readonly-style">%s</style>' % _READONLY_STYLE
        source = ""
        if self.source_url:
            saved = (" on " + self.saved_at) if self.saved_at else ""
            source = " Saved from <span>%s</span>%s." % (
                html.escape(self.source_url, quote=True), html.escape(saved))
        self.banner = (
            '<div id="sitegrab-readonly-banner" role="note" '
            'data-sitegrab-readonly="true">Read-only copy. Links and forms do '
            'not work.%s</div>' % source)

    @staticmethod
    def _clean(tag, attrs):
        ltag = tag.lower()
        cleaned = []
        for name, value in attrs:
            lname = name.lower()
            if lname.startswith("on"):
                continue
            if lname in ("ping", "srcdoc", "formaction", "formmethod",
                         "formenctype", "formtarget"):
                continue
            if value is not None:
                text = str(value).strip().lower()
                if text.startswith(("javascript:", "vbscript:")):
                    continue
            cleaned.append([name, value])

        def get(name):
            for item in cleaned:
                if item[0].lower() == name:
                    return item[1]
            return None

        def remove(*names):
            cleaned[:] = [item for item in cleaned
                          if item[0].lower() not in names]

        def setv(name, value=None):
            remove(name)
            cleaned.append([name, value])

        remove("contenteditable", "autofocus")
        if ltag == "link":
            rels = set(str(get("rel") or "").lower().split())
            if rels & {"prefetch", "preload", "modulepreload", "preconnect",
                       "dns-prefetch", "prerender", "manifest"}:
                return None
        if ltag == "meta":
            http = str(get("http-equiv") or "").strip().lower()
            if http in ("refresh", "content-security-policy", "x-frame-options"):
                return None
        elif ltag == "html":
            setv("data-sitegrab-readonly", "true")
        elif ltag in ("a", "area"):
            remove("href", "xlink:href", "target", "download", "rel", "hreflang")
            setv("data-sitegrab-readonly", "true")
            setv("aria-disabled", "true")
            setv("tabindex", "-1")
        elif ltag == "form":
            remove("action", "method", "enctype", "target", "accept-charset")
            setv("inert", None)
            setv("data-sitegrab-readonly", "true")
        elif ltag == "button":
            remove("popovertarget", "command", "commandfor")
            setv("disabled", None)
            setv("data-sitegrab-readonly", "true")
        elif ltag == "input":
            itype = str(get("type") or "text").strip().lower()
            if itype in _READONLY_CONTROL_TYPES:
                setv("disabled", None)
            elif itype not in ("hidden",):
                setv("readonly", None)
            setv("data-sitegrab-readonly", "true")
        elif ltag == "textarea":
            setv("readonly", None)
            setv("data-sitegrab-readonly", "true")
        elif ltag == "select":
            setv("disabled", None)
            setv("data-sitegrab-readonly", "true")
        elif ltag in ("iframe", "frame"):
            remove("src", "data-src", "name")
            setv("data-sitegrab-readonly", "true")
        return cleaned

    @staticmethod
    def _tag_text(tag, attrs, end=""):
        parts = ["<", tag]
        for name, value in attrs:
            if value is None:
                parts.append(" " + name)
            else:
                parts.append(' %s="%s"' % (name, html.escape(str(value), quote=True)))
        parts.append(end + ">")
        return "".join(parts)

    def handle_decl(self, decl):
        self.out.append("<!%s>" % decl)

    def handle_starttag(self, tag, attrs):
        ltag = tag.lower()
        if ltag == "script":
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        cleaned = self._clean(tag, attrs)
        if cleaned is None:
            return
        if ltag == "style":
            self.in_style = True
        self.out.append(self._tag_text(tag, cleaned))
        if ltag == "head":
            self.out.append(self.meta + self.style)
            self.head_done = True
        elif ltag == "body":
            self.out.append(self.banner)
            self.banner_done = True

    def handle_startendtag(self, tag, attrs):
        ltag = tag.lower()
        if ltag == "script" or self.skip_depth:
            return
        cleaned = self._clean(tag, attrs)
        if cleaned is None:
            return
        self.out.append(self._tag_text(tag, cleaned, end=" /"))

    def handle_endtag(self, tag):
        ltag = tag.lower()
        if ltag == "script":
            if self.skip_depth:
                self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if ltag == "style":
            self.in_style = False
        self.out.append("</%s>" % tag)

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.in_style:
            self.out.append(data)
        else:
            self.out.append(html.escape(data, quote=False))

    def handle_comment(self, data):
        return

    def handle_pi(self, data):
        return

    def result(self):
        if not self.banner_done:
            self.out.append(self.banner)
        if not self.head_done:
            self.out.insert(0, self.meta + self.style)
        return "".join(self.out)


def make_readonly_html(html_text, source_url="", saved_at=""):
    """Return a readable copy with scripts removed, links and forms inert."""
    converter = _ReadonlyConverter(source_url=source_url, saved_at=saved_at)
    try:
        converter.feed(html_text or "")
        converter.close()
    except Exception:
        pass
    return converter.result()
