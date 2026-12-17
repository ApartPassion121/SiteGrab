"""Read CSS for files, without matching text inside comments or strings.

This is a small tokenizer. It reads url(), @import, image-set() and src()
values. It skips comments and ordinary strings, so a rule such as
`content: "logo.js"` is not a file.
"""

from __future__ import annotations

import posixpath
import re

from . import jsparse

_BLOCKED = ("data:", "blob:", "javascript:", "about:", "file:",
            "var(", "env(", "attr(", "local(")


def find_css_urls(text):
    """Yield (value, start, end, is_custom) for each CSS file address."""
    reader = _Reader(text or "")
    return reader.scan()


class _Reader:
    def __init__(self, text):
        self.text = text
        self.length = len(text)
        self.pos = 0
        self.found = []
        self.decl_start = 0

    def scan(self):
        while self.pos < self.length:
            ch = self.text[self.pos]
            nxt = self.text[self.pos + 1] if self.pos + 1 < self.length else ""
            if ch in " \t\r\n\f\v":
                self.pos += 1
                continue
            if ch == "/" and nxt == "*":
                end = self.text.find("*/", self.pos + 2)
                self.pos = self.length if end < 0 else end + 2
                continue
            if ch in "\"'":
                _raw, self.pos = self._string(self.pos)
                continue
            if ch == "@":
                self._at_rule()
                self.decl_start = self.pos
                continue
            if ch in ";{}":
                # A declaration starts after a real delimiter. Delimiters in
                # strings and comments never reach this point.
                self.decl_start = self.pos + 1
                self.pos += 1
                continue
            if _ident_start(ch):
                self._identifier()
                continue
            self.pos += 1
        self.found.sort(key=lambda item: item[1])
        return self.found

    def _at_rule(self):
        start = self.pos
        self.pos += 1
        name_start = self.pos
        while self.pos < self.length and _ident_char(self.text[self.pos]):
            self.pos += 1
        name = self.text[name_start:self.pos].lower()
        if name == "import":
            self.pos = self._skip_space(self.pos)
            if self.text[self.pos:self.pos + 3].lower() == "url":
                after = self._skip_space(self.pos + 3)
                if after < self.length and self.text[after] == "(":
                    item = self._url(after)
                    if item is not None:
                        value, value_start, value_end, self.pos = item
                        if not _blocked_value(value):
                            self._add(value, value_start, value_end,
                                      self._custom(start))
            elif self.pos < self.length and self.text[self.pos] in "\"'":
                value, end = self._string(self.pos)
                span_start = self.pos + 1
                span_end = end - 1
                if not _blocked_value(value):
                    self._add(value, span_start, span_end, False)
                self.pos = end
            self.pos = self._to_semicolon(self.pos)
            return
        if name in ("namespace", "charset"):
            self.pos = self._to_semicolon(self.pos)
            return
        # Other at-rules can hold normal url() values.

    def _identifier(self):
        start = self.pos
        self.pos += 1
        while self.pos < self.length and _ident_char(self.text[self.pos]):
            self.pos += 1
        name = self.text[start:self.pos].lower()
        after = self._skip_space(self.pos)
        if after >= self.length or self.text[after] != "(":
            return
        if name == "url":
            item = self._url(after)
            if item is None:
                return
            value, value_start, value_end, self.pos = item
            if _blocked_value(value):
                return
            self._add(value, value_start, value_end, self._custom(start))
            return
        if name in ("image-set", "-webkit-image-set", "src"):
            end = self._matching_paren(after)
            if end is None:
                self.pos = after + 1
                return
            self._loose_strings(after + 1, end, self._custom(start))
            self.pos = end + 1
            return

    def _url(self, open_pos):
        """Read url( ... ). Return value, span and the position after it."""
        i = self._skip_space(open_pos + 1)
        if i >= self.length:
            return None
        if self.text[i] in "\"'":
            quote = self.text[i]
            raw, end = self._string(i)
            close = self._skip_space(end)
            if close >= self.length or self.text[close] != ")":
                return None
            return _unescape(raw), i + 1, end - 1, close + 1
        start = i
        while i < self.length and self.text[i] != ")":
            if self.text[i] == "\\" and i + 1 < self.length:
                i += 2
            else:
                i += 1
        if i >= self.length:
            return None
        raw = self.text[start:i]
        left = len(raw) - len(raw.lstrip())
        right = len(raw.rstrip())
        value = _unescape(raw.strip())
        return value, start + left, start + right, i + 1

    def _string(self, start):
        """Read a CSS string. Return its raw text and the position after it."""
        quote = self.text[start]
        i = start + 1
        raw_start = i
        while i < self.length:
            ch = self.text[i]
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                return self.text[raw_start:i], i + 1
            if ch in "\r\n":
                return self.text[raw_start:i], i
            i += 1
        return self.text[raw_start:i], i

    def _loose_strings(self, start, end, custom):
        """Read strings and url() values inside image-set() or src()."""
        i = start
        while i < end:
            ch = self.text[i]
            nxt = self.text[i + 1] if i + 1 < end else ""
            if ch in " \t\r\n\f\v":
                i += 1
                continue
            if ch == "/" and nxt == "*":
                close = self.text.find("*/", i + 2, end)
                i = end if close < 0 else close + 2
                continue
            if ch in "\"'":
                value, after = self._string(i)
                if after > end:
                    return
                if _css_filename(_unescape(value)):
                    self._add(_unescape(value), i + 1, after - 1, custom)
                i = after
                continue
            if ch.isalpha() or ch in "_-":
                name_start = i
                i += 1
                while i < end and _ident_char(self.text[i]):
                    i += 1
                name = self.text[name_start:i].lower()
                after = self._skip_space(i)
                if name == "url" and after < end and self.text[after] == "(":
                    item = self._url(after)
                    if item is not None:
                        value, value_start, value_end, self.pos = item
                        if not _blocked_value(value):
                            self._add(value, value_start, value_end, custom)
                        i = self.pos
                        continue
                continue
            i += 1

    def _matching_paren(self, open_pos):
        depth = 1
        i = open_pos + 1
        while i < self.length:
            ch = self.text[i]
            nxt = self.text[i + 1] if i + 1 < self.length else ""
            if ch == "/" and nxt == "*":
                close = self.text.find("*/", i + 2)
                i = self.length if close < 0 else close + 2
                continue
            if ch in "\"'":
                _raw, i = self._string(i)
                continue
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        return None

    def _to_semicolon(self, start):
        i = start
        while i < self.length:
            ch = self.text[i]
            nxt = self.text[i + 1] if i + 1 < self.length else ""
            if ch == "/" and nxt == "*":
                close = self.text.find("*/", i + 2)
                i = self.length if close < 0 else close + 2
                continue
            if ch in "\"'":
                _raw, i = self._string(i)
                continue
            if ch == ";":
                return i + 1
            if ch == "}":
                return i
            i += 1
        return i

    def _skip_space(self, pos):
        i = pos
        while i < self.length:
            ch = self.text[i]
            if ch in " \t\r\n\f\v":
                i += 1
                continue
            if ch == "/" and i + 1 < self.length and self.text[i + 1] == "*":
                close = self.text.find("*/", i + 2)
                i = self.length if close < 0 else close + 2
                continue
            break
        return i

    def _custom(self, position):
        prefix = self.text[self.decl_start:position]
        return re.match(r"\s*--[\w-]+\s*:", prefix) is not None

    def _add(self, value, start, end, custom):
        value = (value or "").strip()
        if not value or end <= start:
            return
        self.found.append((value, start, end, bool(custom)))


def _blocked_value(value):
    low = (value or "").strip().lower()
    if not low or low.startswith("#"):
        return True
    return low.startswith(_BLOCKED)


def _css_filename(value):
    value = (value or "").strip()
    if not value or len(value) > 2048:
        return False
    if any(ch in value for ch in " \t\r\n\"'`\\"):
        return False
    low = value.lower()
    if low.startswith(_BLOCKED) or low.startswith("#"):
        return False
    if low.startswith(("http://", "https://", "//", "/", "./", "../")):
        return True
    clean = value.split("?", 1)[0].split("#", 1)[0]
    return posixpath.splitext(clean)[1].lower() in jsparse.ASSET_EXTS


def _unescape(value):
    out = []
    i = 0
    length = len(value)
    while i < length:
        ch = value[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= length:
            break
        if value[i] in "\r\n":
            if value[i] == "\r" and i + 1 < length and value[i + 1] == "\n":
                i += 1
            i += 1
            continue
        if value[i] in "0123456789abcdefABCDEF":
            start = i
            count = 0
            while (i < length and count < 6
                   and value[i] in "0123456789abcdefABCDEF"):
                i += 1
                count += 1
            digits = value[start:i]
            if i < length and value[i] in " \t\r\n\f":
                i += 1
            try:
                out.append(chr(int(digits, 16)))
            except ValueError:
                pass
            continue
        out.append(value[i])
        i += 1
    return "".join(out)


def _ident_start(ch):
    return ch.isalpha() or ch in "_-" or ord(ch) > 127


def _ident_char(ch):
    return ch.isalnum() or ch in "_-" or ord(ch) > 127
