"""Read a JavaScript file for links, without guessing from raw text.

This is a small tokenizer, not a full JavaScript parser. It skips comments
and regular expressions, and reads quoted strings, static template strings
and import calls. It needs only the Python standard library.
"""

from __future__ import annotations

import posixpath
from urllib.parse import urlsplit

# A page address may use these endings.
PAGE_EXTS = {".html", ".htm", ".xhtml", ".php", ".asp", ".aspx", ".jsp", ".shtml"}

# File types that a script can load at run time.
ASSET_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".svg", ".ico", ".bmp",
    ".mp4", ".webm", ".mov", ".m4v", ".mp3", ".wav", ".ogg", ".m4a",
    ".json", ".xml", ".txt", ".csv", ".vtt", ".srt",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".glb", ".gltf", ".bin", ".ktx2", ".hdr", ".exr", ".drc",
    ".fbx", ".obj", ".mtl", ".stl", ".ply", ".wasm", ".basis",
    ".lottie", ".riv", ".atlas", ".fnt", ".css",
    ".js", ".mjs", ".cjs", ".map", ".webmanifest", ".pdf", ".zip", ".gz",
}

# A file with no extension can live under one of these folders.
ASSET_ROUTE_PREFIXES = (
    "assets/", "static/", "media/", "images/", "img/", "fonts/", "js/",
    "css/", "data/", "files/", "uploads/", "cdn/", "dist/", "build/",
    "public/", "vendor/", "models/", "libs/", "content/", "downloads/",
    "download/", "wp-content/", "wp-includes/", "themes/", "plugins/",
    "storage/", "docs-assets/", "api/",
)

# A folder with one of these names is a file folder, not a page.
ASSET_DIR_NAMES = {
    "assets", "static", "media", "js", "css", "fonts", "models", "libs",
    "draco", "images", "img", "wp-content", "wp-includes", "themes",
    "plugins", "uploads", "cdn", "dist", "build", "public", "vendor",
    "data", "files", "downloads", "storage", "api",
}

# Strings that are not web addresses.
BLOCKED_PREFIXES = (
    "data:", "blob:", "javascript:", "mailto:", "tel:", "sms:", "about:",
    "file:", "ftp:", "irc:", "chrome:", "chrome-extension:", "moz-extension:",
    "ws:", "wss:", "intent:", "market:", "itms:", "geo:", "callto:",
    "skype:", "webcal:", "feed:", "bitcoin:", "ethereum:",
)

_REGEX_KEYWORDS = {
    "return", "typeof", "instanceof", "in", "of", "new", "delete", "void",
    "throw", "case", "yield", "await", "do", "else",
}

_REGEX_PUNCT = {
    "(", "[", "{", ",", ";", ":", "?", "=", "=>", "!", "&&", "||", "??",
    "+", "-", "*", "%", "^", "&", "|", "~", "<", ">",
}


def find_script_urls(text):
    """Return imports, asset strings, page addresses and folder strings."""
    reader = _Reader(text or "")
    reader.scan()
    assets = set()
    pages = set()
    dirs = set()
    for value in reader.values:
        kind = _classify(value)
        if kind is None:
            continue
        is_asset, is_page, is_dir = kind
        if is_asset:
            assets.add(value)
        if is_page:
            pages.add(value)
        if is_dir:
            dirs.add(value)
    return {
        "imports": sorted(reader.imports),
        "assets": sorted(assets),
        "pages": sorted(pages),
        "dirs": sorted(dirs),
    }


def find_all_strings(text):
    """Return every string or static template value in a script."""
    reader = _Reader(text or "")
    reader.scan()
    return sorted(reader.values)


def strip_comments(text):
    """Return JavaScript text with comments replaced by spaces."""
    source = text or ""
    spans = []
    _Reader(source, comments=spans).scan()
    if not spans:
        return source
    pieces = []
    pos = 0
    for start, end in spans:
        pieces.append(source[pos:start])
        pieces.append("".join(ch if ch in "\r\n" else " "
                              for ch in source[start:end]))
        pos = end
    pieces.append(source[pos:])
    return "".join(pieces)


def _under_asset_route(path):
    clean = path.lstrip("/").lower()
    return any(clean.startswith(prefix) for prefix in ASSET_ROUTE_PREFIXES)


def _classify(value):
    """Return (asset, page, folder) for a string, or None."""
    value = (value or "").strip()
    if not value or len(value) > 2048:
        return None
    if any(ch in value for ch in " \t\r\n\0<>\"'`\\$"):
        return None
    if value.startswith(("#", "?")) or value == "." or value == "..":
        return None
    low = value.lower()
    if low.startswith(BLOCKED_PREFIXES):
        return None
    if low.startswith("http://") or low.startswith("https://"):
        parts = urlsplit(value)
        if not parts.hostname:
            return None
        prefix = "full"
    elif value.startswith("//"):
        parts = urlsplit("https:" + value)
        if not parts.hostname:
            return None
        prefix = "full"
    elif value.startswith("/"):
        parts = urlsplit(value)
        prefix = "root"
    elif value.startswith(("./", "../")):
        parts = urlsplit(value)
        prefix = "relative"
    else:
        if value.startswith(".") or "://" in value:
            return None
        parts = urlsplit(value)
        prefix = "bare"

    path = parts.path or ""
    if not path or path == "/":
        return None
    if "${" in value or "{" in value or "}" in value:
        return None

    ext = posixpath.splitext(path)[1].lower()
    ends_slash = path.endswith("/")
    last = posixpath.basename(path.rstrip("/")).lower()
    is_asset = ext in ASSET_EXTS
    is_page = ext in PAGE_EXTS
    is_dir = ends_slash

    if ext == "" and ends_slash:
        # A full or root folder address can be a page. A bare or relative
        # folder string is only a base for other files, never a page.
        if (prefix in ("full", "root") and last
                and last not in ASSET_DIR_NAMES
                and not parts.query and not parts.fragment):
            is_page = True
    elif ext == "" and _under_asset_route(path):
        is_asset = True
    elif ext == "" and last in ASSET_DIR_NAMES:
        is_dir = True
    elif ext == "" and prefix == "full":
        # A full address with no extension is a page, as in the old rule.
        if not parts.query and not parts.fragment:
            is_page = True

    if (is_asset and prefix == "bare" and ext in (".js", ".mjs", ".cjs")
            and "/" not in path):
        # A bare script name such as "logo.js" is not a path. Script files
        # need a path before them, as the old scanner required.
        is_asset = False

    if is_page and (parts.query or parts.fragment):
        is_page = False
    if is_dir and (parts.query or parts.fragment):
        is_dir = False
    if is_asset and parts.scheme not in ("", "http", "https") and prefix == "full":
        return None
    if not (is_asset or is_page or is_dir):
        return None
    return is_asset, is_page, is_dir


class _Reader:
    def __init__(self, text, comments=None):
        self.text = text
        self.length = len(text)
        self.pos = 0
        self.values = set()
        self.imports = set()
        self.history = []
        self.comments = comments

    def scan(self):
        self._scan_code()

    # ---- one token stream; a template expression can call this again ----

    def _scan_code(self, stop_at_brace=False):
        brace_depth = 0
        while self.pos < self.length:
            ch = self.text[self.pos]
            nxt = self.text[self.pos + 1] if self.pos + 1 < self.length else ""
            if ch in " \t\r\n\f\v":
                self.pos += 1
                continue
            if ch == "/" and nxt == "/":
                start = self.pos
                self.pos += 2
                while self.pos < self.length and self.text[self.pos] not in "\r\n":
                    self.pos += 1
                if self.comments is not None:
                    self.comments.append((start, self.pos))
                continue
            if ch == "/" and nxt == "*":
                start = self.pos
                end = self.text.find("*/", self.pos + 2)
                self.pos = self.length if end < 0 else end + 2
                if self.comments is not None:
                    self.comments.append((start, self.pos))
                continue
            if ch in "\"'":
                value, end = self._read_string(ch)
                self._value(value)
                self._push("string", value)
                self.pos = end
                continue
            if ch == "`":
                value, end, static = self._read_template()
                if static:
                    self._value(value)
                self._push("template", value if static else "")
                self.pos = end
                continue
            if ch == "/" and self._regex_allowed():
                self._skip_regex()
                self._push("regex", "")
                continue
            if ch.isalpha() or ch in "_$":
                start = self.pos
                self.pos += 1
                while self.pos < self.length:
                    char = self.text[self.pos]
                    if char.isalnum() or char in "_$":
                        self.pos += 1
                    else:
                        break
                self._push("ident", self.text[start:self.pos])
                continue
            if ch.isdigit():
                start = self.pos
                self.pos += 1
                while self.pos < self.length and self.text[self.pos] in "0123456789abcdefABCDEFxX.eE+-":
                    self.pos += 1
                self._push("number", self.text[start:self.pos])
                continue
            if ch == "=" and nxt == ">":
                self._push("punct", "=>")
                self.pos += 2
                continue
            if ch == "?" and nxt == ".":
                self._push("punct", "?.")
                self.pos += 2
                continue
            if ch == "&" and nxt == "&":
                self._push("punct", "&&")
                self.pos += 2
                continue
            if ch == "|" and nxt == "|":
                self._push("punct", "||")
                self.pos += 2
                continue
            if ch == "?" and nxt == "?":
                self._push("punct", "??")
                self.pos += 2
                continue
            if stop_at_brace:
                if ch == "{":
                    brace_depth += 1
                elif ch == "}":
                    if brace_depth == 0:
                        self.pos += 1
                        return
                    brace_depth -= 1
            self._push("punct", ch)
            self.pos += 1

    def _push(self, kind, value):
        self.history.append((kind, value))
        if len(self.history) > 4:
            del self.history[:-4]

    def _value(self, value):
        if not isinstance(value, str) or not value:
            return
        self.values.add(value)
        history = self.history
        if not history:
            return
        prev = history[-1]
        prev2 = history[-2] if len(history) >= 2 else None
        prev3 = history[-3] if len(history) >= 3 else None
        from_import = False
        if prev == ("ident", "import"):
            if prev2 != ("punct", ".") and prev2 != ("punct", "?."):
                from_import = True
        elif prev == ("punct", "(") and prev2 in (
                ("ident", "import"), ("ident", "require")):
            if prev3 not in (("punct", "."), ("punct", "?.")):
                from_import = True
        elif prev == ("ident", "from"):
            if prev2 not in (("punct", "."), ("punct", "?.")):
                from_import = True
        if from_import:
            self.imports.add(value)

    # ---- literals ----------------------------------------------------

    def _read_string(self, quote):
        start = self.pos + 1
        self.pos = start
        out = []
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch == "\\":
                value, self.pos = self._escape()
                out.append(value)
                continue
            if ch == quote:
                self.pos += 1
                return "".join(out), self.pos
            if ch in "\r\n":
                return "".join(out), self.pos
            out.append(ch)
            self.pos += 1
        return "".join(out), self.pos

    def _read_template(self):
        self.pos += 1  # the opening backtick
        out = []
        static = True
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch == "\\":
                value, self.pos = self._escape()
                out.append(value)
                continue
            if ch == "`":
                self.pos += 1
                return "".join(out), self.pos, static
            if ch == "$" and self.pos + 1 < self.length and self.text[self.pos + 1] == "{":
                static = False
                self.pos += 2
                self._scan_code(stop_at_brace=True)
                continue
            out.append(ch)
            self.pos += 1
        return "".join(out), self.pos, False

    def _escape(self):
        """Read a JavaScript escape. Return its text and the new position."""
        self.pos += 1
        if self.pos >= self.length:
            return "\\", self.pos
        ch = self.text[self.pos]
        if ch == "\r":
            self.pos += 1
            if self.pos < self.length and self.text[self.pos] == "\n":
                self.pos += 1
            return "", self.pos
        if ch == "\n":
            self.pos += 1
            return "", self.pos
        simple = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f",
                  "v": "\v", "0": "\0", "\\": "\\", "'": "'", '"': '"',
                  "`": "`", "/": "/"}
        if ch in simple and not (ch == "0" and self.pos + 1 < self.length
                                 and self.text[self.pos + 1].isdigit()):
            self.pos += 1
            return simple[ch], self.pos
        if ch == "x":
            digits = self.text[self.pos + 1:self.pos + 3]
            if len(digits) == 2:
                try:
                    self.pos += 3
                    return chr(int(digits, 16)), self.pos
                except ValueError:
                    pass
        if ch == "u":
            if self.pos + 1 < self.length and self.text[self.pos + 1] == "{":
                end = self.text.find("}", self.pos + 2)
                if end >= 0:
                    digits = self.text[self.pos + 2:end]
                    try:
                        self.pos = end + 1
                        return chr(int(digits, 16)), self.pos
                    except (ValueError, OverflowError):
                        pass
            digits = self.text[self.pos + 1:self.pos + 5]
            if len(digits) == 4:
                try:
                    self.pos += 5
                    return chr(int(digits, 16)), self.pos
                except ValueError:
                    pass
        if ch.isdigit() and ch != "9":
            start = self.pos
            end = min(self.length, start + 3)
            while self.pos < end and self.text[self.pos] in "01234567":
                self.pos += 1
            try:
                return chr(int(self.text[start:self.pos], 8)), self.pos
            except ValueError:
                pass
        self.pos += 1
        return ch, self.pos

    # ---- regular expressions ----------------------------------------

    def _regex_allowed(self):
        if not self.history:
            return True
        kind, value = self.history[-1]
        if kind == "punct":
            return value in _REGEX_PUNCT
        if kind == "ident":
            return value in _REGEX_KEYWORDS
        return False

    def _skip_regex(self):
        self.pos += 1
        in_class = False
        while self.pos < self.length:
            ch = self.text[self.pos]
            if ch == "\\":
                self.pos += 2
                continue
            if ch in "\r\n":
                return
            if ch == "[":
                in_class = True
            elif ch == "]":
                in_class = False
            elif ch == "/" and not in_class:
                self.pos += 1
                while self.pos < self.length and (
                        self.text[self.pos].isalpha()
                        or self.text[self.pos] in "_$"):
                    self.pos += 1
                return
            self.pos += 1
