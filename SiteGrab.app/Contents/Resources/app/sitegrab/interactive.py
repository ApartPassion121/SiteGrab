"""Find small coding exercises and save their test cases.

A page extractor returns a small JSON record when a page has a Java method,
a POST form and visible sample tests.  The record is saved next to the page
as ``<page>.sitegrab-tests.json``.  The local server can use it later to
run the same tests without a network connection.
"""

from __future__ import annotations

import ast
import html
import json
import os
import posixpath
import re
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

TOKEN_PLACEHOLDER = "__SITEGRAB_TOKEN__"
SIDECAR_SUFFIX = ".sitegrab-tests.json"
LOCAL_RUN_PATH = "/_sitegrab/run"
RUN_ENDPOINTS = ("/run", "/runx")

_BLOCKS = {"p", "div", "br", "td", "th", "tr", "pre", "li", "h1", "h2",
           "h3", "h4", "h5", "h6", "section", "article", "form", "table",
           "button", "ul", "ol", "a", "span"}
_SIGNATURE_RE = re.compile(
    r"(?:(public|private|protected)\s+)?(?:static\s+)?"
    r"([A-Za-z_$][\w$]*(?:\s*<[^>{};]*>)?(?:\[\])?)"
    r"\s+([A-Za-z_$][\w$]*)\s*\(([^(){};]*)\)\s*(?:\{|throws\b|$)",
    re.S,
)
_TEST_RE = re.compile(
    r"([A-Za-z_$][\w$]*)\s*\(([^()\n]*)\)\s*"
    r"(?:->|→|=>|returns?)\s*([^\n;]+)",
    re.I,
)
_CLASS_RE = re.compile(r"\bclass\s+([A-Za-z_$][\w$]*)")
_EDITOR_VALUE_RE = re.compile(
    r"\bsetValue\s*\(\s*('(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")", re.S)
_PARAM_RE = re.compile(r"^\s*(?:final\s+)?(.+?)\s+([A-Za-z_$][\w$]*)\s*$")
_NOT_METHODS = {"if", "for", "while", "switch", "catch", "new", "return",
                "throw", "else", "do", "try", "synchronized"}
_KNOWN_RETURNS = {
    "void", "boolean", "byte", "char", "short", "int", "long", "float",
    "double", "String", "Integer", "Boolean", "Character", "Long", "Double",
    "Float", "Short", "Byte", "Object", "List", "ArrayList", "Map",
    "HashMap", "Set", "HashSet", "Collection", "Iterable",
}

_EXTRACTORS = []


def register_extractor(func):
    """Add a page extractor. The first result with tests wins."""
    _EXTRACTORS.append(func)
    return func


def extract_page(html_text, page_url, page_rel):
    """Run the registered extractors and return one normalized record."""
    for extractor in tuple(_EXTRACTORS):
        try:
            data = extractor(html_text, page_url, page_rel)
        except Exception:
            continue
        if not isinstance(data, dict) or not data.get("endpoint"):
            continue
        if not data.get("tests") or not data.get("method"):
            continue
        data = dict(data)
        data.setdefault("version", 1)
        data["page"] = page_rel
        data["source_url"] = page_url
        return data
    return None


def sidecar_rel(page_rel):
    return page_rel + SIDECAR_SUFFIX


def _inside(root, path):
    real_root = os.path.realpath(root)
    try:
        return os.path.commonpath([real_root, os.path.realpath(path)]) == real_root
    except ValueError:
        return False


def safe_page_path(root, page_rel):
    """Return the real page path, or None for a path outside the site."""
    text = (page_rel or "").replace("\\", "/")
    if not text or "\x00" in text:
        return None
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        return None
    full = os.path.join(root, *parts) if parts else root
    return full if _inside(root, full) else None


def write_sidecar(site_dir, page_rel, data):
    """Write one sidecar file next to a page. Returns its path."""
    page = safe_page_path(site_dir, page_rel)
    if page is None:
        raise ValueError("bad page path")
    path = page + SIDECAR_SUFFIX
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
        handle.write("\n")
    os.replace(temporary, path)
    return path


def _read_sidecar_file(path, root):
    if not _inside(root, path) or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not data.get("endpoint") or not data.get("method"):
        return None
    tests = data.get("tests")
    if not isinstance(tests, list) or not tests:
        return None
    return data


def load_sidecar(root, page_rel):
    """Load a sidecar record for a page, or return None."""
    page = safe_page_path(root, page_rel)
    if page is None:
        return None
    return _read_sidecar_file(page + SIDECAR_SUFFIX, root)


def find_sidecar_by_problem(root, problem_id):
    """Find a sidecar when a shared AJAX script sends only its problem id."""
    wanted = str(problem_id or "").strip()
    if not wanted:
        return None
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if not name.startswith(".")]
        for name in files:
            if not name.endswith(SIDECAR_SUFFIX):
                continue
            path = os.path.join(folder, name)
            data = _read_sidecar_file(path, root)
            if data is not None and str(data.get("problem_id") or "") == wanted:
                return data
    return None


def local_run_url(page_rel):
    return "%s?page=%s&sitegrab_token=%s" % (
        LOCAL_RUN_PATH, quote(page_rel, safe="/"), TOKEN_PLACEHOLDER)


def generic_run_url():
    """A page-less URL for a shared AJAX script; the body carries the id."""
    return "%s?sitegrab_token=%s" % (LOCAL_RUN_PATH, TOKEN_PLACEHOLDER)


def endpoint_matches(value, endpoint, base_url=""):
    """True when a form action or script string names the captured endpoint."""
    raw = html.unescape(str(value or "")).strip()
    if not raw or not endpoint:
        return False
    absolute = urljoin(base_url, raw) if base_url else raw
    path = urlsplit(absolute).path
    wanted = endpoint if endpoint.startswith("/") else "/" + endpoint
    if path.rstrip("/") == wanted.rstrip("/"):
        return True
    # A relative action such as "run" is also the endpoint.
    return path.lstrip("/").rstrip("/") == wanted.lstrip("/").rstrip("/")


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms = []
        self.text_parts = []
        self.title_parts = []
        self.code_parts = []
        self._form = None
        self._textarea = None
        self._textarea_parts = []
        self._code_depth = 0
        self._ace_line_depth = 0
        self.ace_line_parts = []
        self._skip = 0
        self._in_title = False

    def _finish_form(self):
        if self._form is not None:
            self.forms.append(self._form)
            self._form = None
        self._textarea = None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style"):
            self._skip += 1
            return
        if tag in ("br", "hr"):
            if self._code_depth:
                target = (self.ace_line_parts if self._ace_line_depth
                          else self.code_parts)
                target.append("\n")
            elif tag == "br":
                self.text_parts.append("\n")
            return
        if tag == "title":
            self._in_title = True
        if tag in _BLOCKS:
            self.text_parts.append("\n")
        if tag == "div":
            values = {name.lower(): (value or "") for name, value in attrs}
            if self._code_depth:
                self._code_depth += 1
                if self._ace_line_depth:
                    self._ace_line_depth += 1
                else:
                    classes = (values.get("class") or "").lower().split()
                    if "ace_line" in classes:
                        self._ace_line_depth = 1
                return
            if (values.get("id") or "").lower() == "ace_div":
                self._code_depth = 1
                self._ace_line_depth = 0
                return
        if tag == "form":
            self._finish_form()
            values = {name.lower(): (value or "") for name, value in attrs}
            self._form = {
                "action": values.get("action", ""),
                "method": (values.get("method") or "get").strip().lower(),
                "name": values.get("name", ""),
                "id": values.get("id", ""),
                "inputs": {},
                "textareas": {},
            }
            return
        if self._form is None:
            return
        values = {name.lower(): (value or "") for name, value in attrs}
        if tag == "input":
            name = values.get("name")
            if name:
                self._form["inputs"][name] = values.get("value", "")
        elif tag == "textarea":
            self._textarea = values.get("name") or "code"
            self._textarea_parts = []

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style"):
            if self._skip:
                self._skip -= 1
            return
        if tag == "title":
            self._in_title = False
        if tag == "div" and self._code_depth:
            if self._ace_line_depth:
                self._ace_line_depth -= 1
                if self._ace_line_depth == 0:
                    # ACE draws each code line in its own div. Keep the
                    # breaks when the rendered page replaces the editor.
                    joined = "".join(self.ace_line_parts)
                    if joined and not joined.endswith("\n"):
                        self.ace_line_parts.append("\n")
            self._code_depth -= 1
            return
        if tag == "textarea" and self._form is not None and self._textarea:
            self._form["textareas"][self._textarea] = "".join(self._textarea_parts)
            self._textarea = None
            self._textarea_parts = []
        if tag == "form":
            self._finish_form()
        if tag in _BLOCKS:
            self.text_parts.append("\n")

    def handle_data(self, data):
        if self._skip:
            return
        if self._code_depth:
            target = (self.ace_line_parts if self._ace_line_depth
                      else self.code_parts)
            target.append(data)
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._textarea is not None:
            self._textarea_parts.append(data)
        else:
            self.text_parts.append(data)

    def finish(self, text):
        self.feed(text)
        self.close()
        self._finish_form()
        # A live ACE editor also holds hidden measurement text. When it
        # draws code lines, use only those and ignore the hidden parts.
        code = "".join(self.ace_line_parts).strip()
        if not code:
            code = "".join(self.code_parts).strip()
        return ("".join(self.text_parts), "".join(self.title_parts), code)


def _split_args(value):
    parts = []
    start = 0
    depth = 0
    quote_char = ""
    escaped = False
    for index, char in enumerate(value):
        if quote_char:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote_char:
                quote_char = ""
            continue
        if char in "\"'":
            quote_char = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            parts.append(value[start:index].strip())
            start = index + 1
    last = value[start:].strip()
    if last:
        parts.append(last)
    return parts


def _expected_token(value):
    text = " ".join(value.strip().split())
    if not text:
        return ""
    for opening, closing in (("\"", "\""), ("'", "'"), ("[", "]")):
        if text.startswith(opening):
            end = text.find(closing, 1)
            if end >= 0:
                return text[:end + 1]
    return text.split()[0].rstrip(".,;")


def _parameter_parts(value):
    parts = []
    for item in _split_args(value):
        match = _PARAM_RE.match(item)
        if not match:
            continue
        kind = " ".join(match.group(1).split())
        name = match.group(2)
        parts.append({"type": kind, "name": name})
    return parts


def _find_signature(code, visible, method_names):
    candidates = []
    for source in (code, visible):
        for match in _SIGNATURE_RE.finditer(source or ""):
            return_type = " ".join(match.group(2).split())
            name = match.group(3)
            if name in _NOT_METHODS:
                continue
            if return_type in _NOT_METHODS:
                continue
            if return_type not in _KNOWN_RETURNS and not return_type.endswith("[]"):
                if not re.match(r"^[A-Z][\w$]*$", return_type):
                    continue
            candidates.append({
                "signature": " ".join(match.group(0).split()),
                "return_type": return_type,
                "method": name,
                "parameters": _parameter_parts(match.group(4)),
                "static": bool(re.search(r"\bstatic\b", match.group(0))),
            })
    if not candidates:
        return None
    if method_names:
        for item in candidates:
            if item["method"] in method_names:
                return item
    candidates.sort(key=lambda item: (item["method"] == "main",
                                      len(item["parameters"])))
    return candidates[0]


def _script_endpoint(html_text, page_url):
    """Find a POST endpoint in saved scripts when a form has no action."""
    for match in re.finditer(
            r"(?:fetch|open)\s*\(\s*(['\"`])([^'\"`]+)\1", html_text or "", re.S):
        value = html.unescape(match.group(2)).strip()
        if not value or value.startswith(("data:", "#")):
            continue
        try:
            path = urlsplit(urljoin(page_url, value)).path
        except ValueError:
            continue
        if path.rstrip("/").endswith(RUN_ENDPOINTS):
            return path
    for match in re.finditer(
            r"<script\b[^>]*\bsrc\s*=\s*(['\"])([^'\"]+)\1",
            html_text or "", re.I | re.S):
        try:
            path = urlsplit(urljoin(page_url, html.unescape(match.group(2)))).path
        except ValueError:
            continue
        if path.rstrip("/").endswith(RUN_ENDPOINTS):
            return path
    return ""


def _editor_code_from_scripts(html_text):
    """Read starter code from editor.setValue("...") when no editor div is left."""
    for match in _EDITOR_VALUE_RE.finditer(html_text or ""):
        raw = match.group(1)
        try:
            value = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            value = raw[1:-1]
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _find_tests(visible, method):
    tests = []
    seen = set()
    for match in _TEST_RE.finditer(visible or ""):
        name = match.group(1)
        if method and name != method:
            continue
        expected = _expected_token(match.group(3))
        if not expected:
            continue
        arguments = _split_args(match.group(2))
        if not arguments:
            arguments = []
        key = (" ".join(arguments), expected)
        if key in seen:
            continue
        seen.add(key)
        tests.append({
            "call": "%s(%s)" % (name, ", ".join(arguments)),
            "input": arguments,
            "expected": expected,
        })
    return tests


@register_extractor
def extract_java_exercise(html_text, page_url, page_rel):
    """Read the method, form and visible tests from a small Java exercise."""
    parser = _PageParser()
    visible, title, editor_code = parser.finish(html_text)
    form = None
    for candidate in parser.forms:
        action = candidate["action"]
        action_path = urlsplit(urljoin(page_url, action)).path if action else ""
        named_editor_form = (candidate["name"].lower() == "codeform"
                             or candidate["id"].lower() == "codeform")
        if action and candidate["method"] != "post":
            continue
        if action_path.rstrip("/").endswith("/run") or candidate["textareas"]:
            form = candidate
            if "run" in action_path:
                break
        elif not action and (named_editor_form or editor_code):
            form = candidate
            break
    if form is None:
        return None
    code_field = "code" if "code" in form["textareas"] else ""
    for name in form["textareas"]:
        if "code" in name.lower() or not code_field:
            code_field = name
    script_code = _editor_code_from_scripts(html_text)
    if not code_field and (editor_code or script_code):
        code_field = "code"
    if not code_field:
        return None
    code = form["textareas"].get(code_field, "") or editor_code or script_code
    if not code:
        return None
    method_names = {match.group(1) for match in _TEST_RE.finditer(visible)}
    signature = _find_signature(code, visible, method_names)
    if signature is None:
        return None
    tests = _find_tests(visible, signature["method"])
    if not tests:
        return None
    if form["action"]:
        action = urljoin(page_url, form["action"])
        endpoint = urlsplit(action).path or "/run"
    else:
        endpoint = _script_endpoint(html_text, page_url) or "/run"
    class_match = _CLASS_RE.search(code)
    return {
        "language": "java",
        "title": " ".join(title.split()),
        "problem_id": form["inputs"].get("id", ""),
        "endpoint": endpoint,
        "endpoint_method": "post",
        "form_name": form["name"] or form["id"],
        "fields": dict(form["inputs"]),
        "code_field": code_field,
        "signature": signature["signature"],
        "return_type": signature["return_type"],
        "method": signature["method"],
        "static": signature["static"],
        "parameters": signature["parameters"],
        "class_name": class_match.group(1) if class_match else "Solution",
        "default_code": code,
        "tests": tests,
    }


def format_result_html(spec, result):
    """Return the small HTML result table expected by a form/AJAX page."""
    title = html.escape(str(spec.get("title") or "Local test"))
    status = html.escape(str(result.get("status") or ""))
    rows = []
    if result.get("compile_output"):
        compile_output = str(result["compile_output"])
        line_match = re.search(r"(?m)[^:\n]+\.java:(\d+):", compile_output)
        line_attr = ""
        if line_match:
            line_attr = ' data-line="%s"' % line_match.group(1)
        if line_match and "line:" not in compile_output:
            compile_output = "line:%s\n%s" % (line_match.group(1), compile_output)
        rows.append(
            '<p class="sitegrab-error-title">Compilation failed</p>'
            '<pre class="sitegrab-error"%s>%s</pre>'
            % (line_attr, html.escape(compile_output)))
    tests = result.get("tests") or []
    if tests:
        parts = ['<table class="sitegrab-results">',
                 "<thead><tr><th>Test</th><th>Expected</th>"
                 "<th>Result</th></tr></thead><tbody>"]
        for index, item in enumerate(tests, 1):
            passed = item.get("ok")
            mark = "OK" if passed else "X"
            actual = item.get("actual", "") or item.get("error", "")
            expected = item.get("expected", "")
            test_class = "sitegrab-pass" if passed else "sitegrab-fail"
            parts.append(
                '<tr class="%s"><td>%d</td><td>%s</td>'
                "<td><strong>%s</strong> %s</td></tr>"
                % (test_class, index, html.escape(str(expected)),
                   mark, html.escape(str(actual))))
        parts.append("</tbody></table>")
        rows.append("".join(parts))
    if result.get("message"):
        rows.append('<p class="sitegrab-message">%s</p>'
                    % html.escape(str(result["message"])))
    return ('<section class="sitegrab-exercise" data-title="%s"'
            ' data-status="%s">%s</section>'
            % (title, status, "".join(rows)))
