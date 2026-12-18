"""Local server profiles, easy text templates, and the type check.

A profile is a small text file with one ``key = value`` on each line. Lines
that start with ``#`` are notes. The parser is deliberately simple so that a
person can open a template in TextEdit and change one value.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unicodedata
from urllib.parse import urljoin, urlsplit

from . import code_runner, jsparse, paths
from .openers import open_url
from .serve import site_url, start_viewer, stop_viewer

PROFILE_DIR = os.path.join(os.path.expanduser("~"), ".sitegrab", "servers")
LOG_DIR = os.path.join(PROFILE_DIR, "logs")
TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "templates")
MAX_PROFILE_BYTES = 40_000
MAX_SCAN_BYTES = 4_000_000
MAX_LOG_TAIL = 9000
NEEDS_LIVE = "This site needs a live server, a copy will not work."
CHECK_HINT = ("The folder check is a hint. It reads saved files only and cannot "
              "find every request that a script builds while it runs.")
MAX_LIVE_REQUESTS = 6

MODES = ("files", "relay", "open", "command", "code")
PROFILE_KEYS = ("name", "template", "mode", "folder", "port", "start",
                "spa", "read_only", "cookies", "target", "command")


def profile_values(profile, **overrides):
    """Profile form values for save(), with settings kept and overrides."""
    values = {key: profile.get(key, "") for key in PROFILE_KEYS}
    values.update({
        "file": profile.get("file", ""),
        "port": profile.get("port", 0),
        "spa": "yes" if profile.get("spa") else "no",
        "read_only": "yes" if profile.get("read_only") else "no",
    })
    values.update(overrides)
    return values

# The id is used by the page. The mode is the server behaviour. Several
# templates can share one mode; they are presets, not extra features.
TEMPLATES = (
    {
        "id": "files", "title": "Files", "mode": "files",
        "description": "Serve a saved folder from this Mac.",
        "defaults": {"spa": "no", "read_only": "no"},
    },
    {
        "id": "spa", "title": "Single-page app", "mode": "files",
        "description": "Clean addresses such as /about go back to index.html.",
        "defaults": {"spa": "yes", "read_only": "no"},
    },
    {
        "id": "game", "title": "Game files", "mode": "files",
        "description": "Serve a browser game with WASM, models and sound.",
        "defaults": {"spa": "no", "read_only": "no"},
    },
    {
        "id": "media", "title": "Media files", "mode": "files",
        "description": "Serve video, audio or PDF files that need range requests.",
        "defaults": {"spa": "no", "read_only": "no"},
    },
    {
        "id": "forms", "title": "Read-only forms", "mode": "files",
        "description": "Read a page with a form; a submit gets a local reply.",
        "defaults": {"spa": "no", "read_only": "yes"},
    },
    {
        "id": "relay", "title": "Live relay", "mode": "relay",
        "description": "The saved page asks its live site for missing files.",
        "defaults": {"spa": "no", "read_only": "no"},
    },
    {
        "id": "relay-spa", "title": "Relay + clean URLs", "mode": "relay",
        "description": "A single-page app plus missing files from the live site.",
        "defaults": {"spa": "yes", "read_only": "no"},
    },
    {
        "id": "relay-auth", "title": "Relay + sign-in", "mode": "relay",
        "description": "Private saved pages; a cookies file is sent to the saved site only.",
        "defaults": {"spa": "no", "read_only": "no"},
    },
    {
        "id": "live-only", "title": "Live site only", "mode": "open",
        "description": "Open the live address, or save a read-only copy of the page you see.",
        "defaults": {"spa": "no", "read_only": "no"},
    },
    {
        "id": "game-server", "title": "Game server", "mode": "command",
        "description": "Start a server program you already have, with a folder and a port.",
        "defaults": {"spa": "no", "read_only": "no"},
    },
    {
        "id": "code", "title": "Custom code", "mode": "code",
        "description": "Run one small Python file in a sandbox on a local port.",
        "defaults": {"spa": "no", "read_only": "no"},
    },
)
TEMPLATE_BY_ID = {item["id"]: item for item in TEMPLATES}

_TRUE = {"yes", "true", "1", "on"}
_FALSE = {"no", "false", "0", "off", ""}
_MEDIA_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".mp3", ".m4a", ".ogg",
               ".wav", ".pdf", ".aac", ".flac"}
_GAME_EXTS = {".wasm", ".glb", ".gltf", ".unityweb", ".pck", ".assetbundle",
              ".data", ".mem", ".wasm.gz", ".br"}


def template_for(template_id):
    return TEMPLATE_BY_ID.get(str(template_id or "").strip().lower())


def template_text(template_id):
    """The example text for a template, or an empty string."""
    item = template_for(template_id)
    if item is None:
        return ""
    path = os.path.join(TEMPLATE_DIR, item["id"] + ".txt")
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read(MAX_PROFILE_BYTES)
    except OSError:
        return ""


def _template_file_values(template_id):
    """Read the key = value lines from one plain text template file."""
    values = {}
    for raw in template_text(template_id).splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().lower()
        if key in PROFILE_KEYS:
            values[key] = value.strip()
    return values


def template_examples():
    """Templates with their plain fields, for the page.

    The values come from the text files in templates/, so an edit in
    TextEdit changes the starting values in the picker.
    """
    items = []
    for item in TEMPLATES:
        fields = {
            "name": item["title"],
            "template": item["id"],
            "mode": item["mode"],
            "folder": "",
            "port": "0",
            "start": "index.html" if item["mode"] in ("files", "relay") else "",
            "spa": item["defaults"].get("spa", "no"),
            "read_only": item["defaults"].get("read_only", "no"),
            "cookies": "",
            "target": "",
            "command": "",
        }
        for key, value in _template_file_values(item["id"]).items():
            if key not in ("folder", "template"):
                fields[key] = value
        fields["name"] = item["title"]
        fields["template"] = item["id"]
        fields["folder"] = ""
        item = dict(item)
        item["fields"] = fields
        item["text"] = template_text(item["id"])
        items.append(item)
    return items


def _bool_value(value, label, errors):
    text = str(value if value is not None else "").strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    errors.append("%s must be yes or no." % label)
    return False


def _port_value(value, errors):
    text = str(value if value is not None else "").strip()
    if not text:
        return 0
    if not text.isdigit():
        errors.append("Port must be a whole number from 0 to 65535.")
        return 0
    number = int(text)
    if number < 0 or number > 65535:
        errors.append("Port must be from 0 to 65535. Use 0 for any free port.")
        return 0
    return number


def _folder_value(value, errors, required, label="Folder"):
    text = str(value or "").strip()
    if not text:
        if required:
            errors.append("%s is needed." % label)
        return ""
    text = os.path.expanduser(text)
    if not os.path.isabs(text):
        errors.append("%s must start with / or ~." % label)
        return ""
    return os.path.abspath(text)


def _live_url(value):
    """A plain http(s) address, or an empty string."""
    text = str(value or "").strip()
    if not text:
        return ""
    if any(ch.isspace() for ch in text):
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    if parts.username or parts.password:
        return ""
    try:
        parts.port
    except ValueError:
        return ""
    return text


def _start_value(value, errors, mode, folder):
    text = str(value or "").strip().replace("\\", "/")
    if mode == "open":
        if text:
            errors.append("A live site has no local start file.")
        return ""
    if mode == "command":
        if text:
            errors.append("This template has no start page.")
        return ""
    if mode == "code":
        path, problem = code_runner.check_script(folder, text)
        if problem:
            errors.append(problem)
            return text
        return path
    if not text:
        errors.append("Start file is needed, for example index.html.")
        return ""
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        errors.append("Start file must stay inside the folder.")
        return ""
    if not parts:
        errors.append("Start file is needed, for example index.html.")
        return ""
    text = "/".join(parts)
    if folder:
        candidate = os.path.join(folder, *parts)
        if not os.path.isfile(candidate):
            errors.append("Start file is not in the folder: %s." % text)
    return text


def parse_profile(text):
    """Read one profile. Returns a dict with an ``errors`` list."""
    values = {}
    errors = []
    lines = str(text or "").splitlines()
    for number, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            errors.append("Line %d: use key = value." % number)
            continue
        key, value = line.split("=", 1)
        key = key.strip().lower()
        value = value.strip()
        if not key:
            errors.append("Line %d: the key is empty." % number)
            continue
        if key not in PROFILE_KEYS:
            errors.append("Line %d: '%s' is not a known field." % (number, key))
            continue
        if key in values:
            errors.append("Line %d: '%s' is set twice." % (number, key))
            continue
        values[key] = value

    profile = {key: values.get(key, "") for key in PROFILE_KEYS}
    template = str(profile.get("template") or "").strip().lower()
    mode = str(profile.get("mode") or "").strip().lower()
    if not mode and template in TEMPLATE_BY_ID:
        mode = TEMPLATE_BY_ID[template]["mode"]
    if mode not in MODES:
        errors.append("Mode must be files, relay, open, command, or code.")
        mode = "files"
    profile["mode"] = mode
    profile["template"] = template
    if not profile["name"].strip():
        profile["name"] = TEMPLATE_BY_ID.get(template, {}).get("title", "")
    profile["name"] = profile["name"].strip()
    if not profile["name"]:
        errors.append("Name is needed.")
    elif len(profile["name"]) > 80:
        errors.append("Name must be 80 letters or fewer.")
    if any(ord(ch) < 32 for ch in profile["name"]):
        errors.append("Name must not have control characters.")

    required_folder = mode in ("files", "relay", "command", "code")
    profile["folder"] = _folder_value(profile.get("folder"), errors,
                                      required_folder, "Folder")
    profile["port"] = _port_value(profile.get("port"), errors)
    profile["spa"] = _bool_value(profile.get("spa"), "Clean URLs", errors)
    profile["read_only"] = _bool_value(profile.get("read_only"), "Read-only forms", errors)
    if mode in ("open", "command", "code"):
        if profile["spa"]:
            errors.append("Clean URLs only work with Files or Live relay.")
        if profile["read_only"]:
            errors.append("Read-only forms only work with Files or Live relay.")
        if profile["port"] and mode == "open":
            errors.append("A live site has no local port.")
    profile["start"] = _start_value(profile.get("start"), errors, mode,
                                    profile["folder"])

    target = str(profile.get("target") or "").strip()
    if target and mode not in ("relay", "open"):
        errors.append("A live address is only used with Live relay or Live site only.")
        target = ""
    if target:
        clean = _live_url(target)
        if not clean:
            errors.append("Live address must start with http:// or https:// and have no name or password in it.")
        else:
            target = clean
    if mode == "open" and not target:
        errors.append("Live site only needs a live address.")
    profile["target"] = target

    cookies = str(profile.get("cookies") or "").strip()
    if cookies:
        if mode not in ("relay", "open"):
            errors.append("Cookies are only used with Live relay or Live site only.")
            cookies = ""
        else:
            cookies = os.path.abspath(os.path.expanduser(cookies))
            # Check the file when the relay or live copy uses it. A saved
            # cookies file can be moved or recreated while the relay is off,
            # and saved-files mode must still start without it.
    profile["cookies"] = cookies

    command = str(profile.get("command") or "").strip()
    if command and mode != "command":
        errors.append("A command is only used with Game server.")
        command = ""
    if mode == "command":
        if not command:
            errors.append("A Game server needs a command.")
        elif len(command) > 2000:
            errors.append("Command must be 2000 letters or fewer.")
        elif "\x00" in command:
            errors.append("Command has a bad character.")
    profile["command"] = command

    profile["errors"] = errors
    profile["error"] = "\n".join(errors)
    profile["file"] = ""
    return profile


def parse_values(values):
    """Read a form-like dict through the same parser."""
    if not isinstance(values, dict):
        raise ValueError("The server fields are missing.")
    text = "\n".join("%s = %s" % (key, str(values.get(key, "") or ""))
                     for key in PROFILE_KEYS)
    profile = parse_profile(text)
    file_name = str(values.get("file") or "").strip()
    if file_name:
        profile["file"] = file_name
    return profile


def profile_filename(name):
    text = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    if not text:
        text = "server"
    return text[:50].strip("-") + ".server"


def profile_text(profile):
    lines = [
        "# SiteGrab server. Change a value after the = sign.",
        "# Lines that start with # are notes. Use TextEdit; no commas or quotes.",
        "# A folder must start with / or ~. Port 0 means any free port.",
    ]
    for key in PROFILE_KEYS:
        value = profile.get(key, "")
        if isinstance(value, bool):
            value = "yes" if value else "no"
        lines.append("%s = %s" % (key, value))
    lines.append("")
    return "\n".join(lines)


def load_profiles(directory=PROFILE_DIR):
    directory = os.path.abspath(os.path.expanduser(directory))
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    items = []
    for name in names:
        if not name.endswith(".server") or name.startswith("."):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read(MAX_PROFILE_BYTES)
            modified = os.path.getmtime(path)
        except OSError:
            continue
        profile = parse_profile(text)
        profile["file"] = name
        profile["text"] = text
        profile["modified"] = modified
        items.append(profile)
    return items


def save_profile(profile, directory=PROFILE_DIR):
    """Write a profile. An empty file name gets a safe, unused name."""
    directory = os.path.abspath(os.path.expanduser(directory))
    if profile.get("errors"):
        raise ValueError(profile.get("error") or "The server fields are not valid.")
    os.makedirs(directory, exist_ok=True)
    file_name = str(profile.get("file") or "").strip()
    if file_name:
        file_name = os.path.basename(file_name)
        if not file_name.endswith(".server") or file_name in (".server",):
            raise ValueError("That server file name is not valid.")
    else:
        base = profile_filename(profile.get("name"))
        file_name = base
        stem = base[:-7]
        counter = 2
        while os.path.exists(os.path.join(directory, file_name)):
            file_name = "%s-%d.server" % (stem, counter)
            counter += 1
    path = os.path.join(directory, file_name)
    text = profile_text(profile)
    handle = None
    temp = ""
    try:
        fd, temp = tempfile.mkstemp(prefix=".server-", dir=directory, text=True)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        temp = ""
    except OSError as exc:
        raise ValueError("Cannot save the server: %s" % exc) from exc
    finally:
        if temp:
            try:
                os.unlink(temp)
            except OSError:
                pass
    profile = dict(profile)
    profile["file"] = file_name
    profile["text"] = text
    return profile


def delete_profile(file_name, directory=PROFILE_DIR):
    file_name = os.path.basename(str(file_name or "").strip())
    if not file_name.endswith(".server") or file_name in (".server",):
        raise ValueError("That server file name is not valid.")
    path = os.path.join(os.path.abspath(os.path.expanduser(directory)), file_name)
    try:
        os.unlink(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ValueError("Cannot remove the server: %s" % exc) from exc
    return True


def _free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def _log_path(profile, log_dir=LOG_DIR):
    os.makedirs(log_dir, exist_ok=True)
    return os.path.join(log_dir, profile_filename(profile.get("name")).replace(".server", ".log"))


def _tail_from_path(path):
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - MAX_LOG_TAIL))
            data = handle.read()
    except OSError:
        return ""
    return data.decode("utf-8", "replace")


def _remove_quietly(path):
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass


def _remove_tree_quietly(path):
    """Remove a private temp folder, even when its contents locked themselves."""
    if not path:
        return
    try:
        if os.path.islink(path) or not os.path.isdir(path):
            os.remove(path)
            return
    except OSError:
        pass
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    for root, dirs, files in os.walk(path):
        for name in dirs:
            item = os.path.join(root, name)
            if os.path.islink(item):
                continue
            try:
                os.chmod(item, 0o700)
            except OSError:
                pass
        for name in files:
            item = os.path.join(root, name)
            if os.path.islink(item):
                continue
            try:
                os.chmod(item, 0o600)
            except OSError:
                pass
    try:
        shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _port_free(port):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", int(port)))
    except OSError:
        return False
    finally:
        sock.close()
    return True


def read_log_tail(file_name, log_dir=LOG_DIR):
    path = os.path.join(log_dir, profile_filename(file_name).replace(".server", ".log"))
    return _tail_from_path(path)


def _start_logged(argv, cwd, env, log_path, header, label, append):
    """Start a program with its header and output in the log file."""
    try:
        with open(log_path, "ab" if append else "wb") as log:
            log.write(header.encode("utf-8"))
            log.flush()
            return subprocess.Popen(
                argv, cwd=cwd, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, env=env,
                start_new_session=True, close_fds=True,
            )
    except OSError as exc:
        raise ValueError("Cannot start %s: %s" % (label, exc)) from exc


def _check_started(process, log_path, message):
    """Raise with the tail of the log when the program stopped at once."""
    if process.poll() is not None:
        tail = _tail_from_path(log_path).strip()
        if tail:
            message += "\n" + tail[-1200:]
        raise ValueError(message)


def _child_entry(kind, process, port, log_path, profile_path="", temp_dir=""):
    """One running entry for a Game server or Custom code program."""
    entry = {"kind": kind, "server": process, "port": port,
             "url": "http://127.0.0.1:%d/" % port, "log": log_path}
    if profile_path:
        entry["profile_path"] = profile_path
    if temp_dir:
        entry["temp_dir"] = temp_dir
    return entry


def _start_code(profile, log_dir):
    """Run one small Python file inside the OS sandbox."""
    rel, problem = code_runner.check_script(profile.get("folder"),
                                            profile.get("start"))
    if problem:
        raise ValueError(problem)
    sandbox = code_runner.find_sandbox()
    if sandbox is None:
        raise ValueError("Custom code needs an OS sandbox. On macOS, sandbox-exec "
                         "is built in. On Linux, install bubblewrap (bwrap).")
    folder = os.path.realpath(os.path.expanduser(profile["folder"]))
    fixed_port = int(profile.get("port") or 0)
    port = fixed_port or _free_port()
    if fixed_port and not _port_free(fixed_port):
        raise ValueError("Port %d is already in use. Pick another port or "
                         "set port = 0." % fixed_port)
    log_path = os.path.realpath(_log_path(profile, log_dir))
    temp_dir = os.path.realpath(tempfile.mkdtemp(prefix="sitegrab-code-tmp-"))
    profile_path = ""
    try:
        argv, env, profile_path = code_runner.build_command(
            folder, rel, port, sandbox, log_path, temp_dir)
        header = "SiteGrab Custom code: %s\nPort %d\n" % (rel, port)
        process = _start_logged(argv, folder, env, log_path, header,
                                "the Python file", False)
        deadline = time.time() + 2.0
        while time.time() < deadline and process.poll() is None:
            try:
                probe = socket.create_connection(("127.0.0.1", port),
                                                 timeout=0.1)
                probe.close()
                break
            except OSError:
                time.sleep(0.05)
        _check_started(process, log_path,
                       "The Python file stopped at once. Check the log.")
    except Exception:
        _remove_quietly(profile_path)
        _remove_tree_quietly(temp_dir)
        raise
    return _child_entry("code", process, port, log_path, profile_path,
                        temp_dir)


def start_profile(profile, log_dir=LOG_DIR):
    """Start one profile. Returns the running entry (never opens the page)."""
    if profile.get("errors"):
        raise ValueError(profile.get("error") or "The server fields are not valid.")
    mode = profile["mode"]
    if mode == "code":
        return _start_code(profile, log_dir)
    if mode in ("files", "relay"):
        relay = mode == "relay"
        read_only = bool(profile.get("read_only")) or _is_readonly_copy(profile.get("folder"))
        try:
            server, port = start_viewer(
                profile["folder"],
                port=int(profile.get("port") or 0),
                exact=bool(profile.get("port")),
                relay=relay,
                # Saved relay settings stay in the profile when the site's
                # relay is off, but the local server must not use them then.
                relay_target=(profile.get("target") or "") if relay else "",
                fallback=(profile.get("start") or "") if profile.get("spa") else "",
                read_only=read_only,
                cookies_file=(profile.get("cookies") or "") if relay else "",
            )
        except ValueError:
            raise
        except OSError as exc:
            raise ValueError("Cannot start the local server: %s" % exc) from exc
        start_path = os.path.join(profile["folder"], *profile["start"].split("/"))
        return {
            "kind": "viewer",
            "server": server,
            "port": int(port),
            "url": site_url(profile["folder"], start_path, port),
            "log": "",
        }
    if mode == "open":
        if not open_url(profile["target"]):
            raise ValueError("Could not open the browser.")
        return {"kind": "open", "server": None, "port": 0,
                "url": profile["target"], "log": ""}
    if mode == "command":
        port = int(profile.get("port") or 0) or _free_port()
        command = profile["command"].replace("{port}", str(port))
        try:
            args = shlex.split(command)
        except ValueError as exc:
            raise ValueError("The command has a quote that is not closed: %s" % exc) from exc
        if not args:
            raise ValueError("The command is empty.")
        log_path = _log_path(profile, log_dir)
        env = os.environ.copy()
        env["PORT"] = str(port)
        env["SITEGRAB_PORT"] = str(port)
        env["SITEGRAB_FOLDER"] = profile["folder"]
        header = ("\n--- %s ---\n%s\n"
                  % (time.strftime("%Y-%m-%d %H:%M:%S"), command))
        process = _start_logged(args, profile["folder"], env, log_path,
                                header, "the command", True)
        time.sleep(0.25)
        _check_started(
            process, log_path,
            "The program stopped at once. Check the command and the log.")
        return _child_entry("command", process, port, log_path)
    raise ValueError("That server type is not ready.")


def stop_running(entry):
    if not entry:
        return
    kind = entry.get("kind")
    server = entry.get("server")
    if kind == "viewer":
        stop_viewer(server)
        return
    if kind in ("command", "code") and server is not None:
        if server.poll() is None:
            try:
                os.killpg(os.getpgid(server.pid), signal.SIGTERM)
            except (AttributeError, OSError):
                try:
                    server.terminate()
                except OSError:
                    pass
            try:
                server.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(server.pid), signal.SIGKILL)
                except (AttributeError, OSError):
                    try:
                        server.kill()
                    except OSError:
                        pass
                try:
                    server.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
    _remove_quietly(entry.get("profile_path"))
    _remove_tree_quietly(entry.get("temp_dir"))


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _is_readonly_copy(folder):
    """True when a saved folder is marked as a read-only live copy."""
    if not folder:
        return False
    return _read_json(os.path.join(folder, ".sitegrab")).get("read_only") is True


def _folder_in_tree(folder, root):
    """True when folder is root or is inside root. root is a real path."""
    text = str(folder or "").strip()
    if not text:
        return False
    text = os.path.expanduser(text)
    if not os.path.isabs(text):
        return False
    try:
        return os.path.commonpath([root, os.path.realpath(text)]) == root
    except ValueError:
        return False


def _scan_folder(folder):
    """Read small text files. This is a local check, not a network request."""
    parts = []
    html_parts = []
    files = []
    total = 0
    count = 0
    for root, dirs, names in os.walk(folder):
        dirs[:] = [name for name in dirs
                   if not name.startswith(".") and name not in ("__MACOSX", "node_modules")]
        for name in names:
            if name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext not in (".html", ".htm", ".js", ".mjs", ".cjs", ".json", ".css"):
                continue
            path = os.path.join(root, name)
            try:
                size = os.path.getsize(path)
                if size > 1_500_000:
                    continue
                with open(path, encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            lower = text.lower()
            parts.append(lower)
            if ext in (".html", ".htm"):
                html_parts.append(lower)
            if ext in (".html", ".htm", ".js", ".mjs", ".cjs"):
                rel = os.path.relpath(path, folder).replace(os.sep, "/")
                files.append((rel, ext, text))
            total += size
            count += 1
            if total > MAX_SCAN_BYTES or count >= 500:
                return "\n".join(parts), "\n".join(html_parts), files
    return "\n".join(parts), "\n".join(html_parts), files


_LIVE_CALL_RE = re.compile(
    r"(?i)\b(?:fetch|axios(?:\.(?:get|post|put|patch|delete))?|"
    r"\$\.(?:get|post|getJSON|ajax))\s*\(\s*(['\"`])([^'\"`\s<>]{1,300})\1")
_LIVE_XHR_RE = re.compile(
    r"(?i)\.open\s*\(\s*(['\"])(get|post|put|patch|delete)\1\s*,\s*"
    r"(['\"`])([^'\"`\s<>]{1,300})\3")
_LIVE_WS_RE = re.compile(
    r"(?i)\bnew\s+WebSocket\s*\(\s*(['\"`])([^'\"`\s<>]{1,300})\1")
_LIVE_EVENTS_RE = re.compile(
    r"(?i)\bnew\s+EventSource\s*\(\s*(['\"`])([^'\"`\s<>]{1,300})\1")
_LIVE_POST_RE = re.compile(
    r"(?i)(?:\.open\s*\(\s*['\"]post['\"]|axios\.post\s*\(|"
    r"fetch\s*\([^)]*method\s*:\s*['\"]post['\"]|"
    r"method\s*:\s*['\"]post['\"])")
_LIVE_FORM_RE = re.compile(
    r"(?i)<form\b[^>]*method\s*=\s*['\"]?post['\"]?[^>]*>")
_LIVE_ACTION_RE = re.compile(r"(?i)\baction\s*=\s*(['\"])([^'\"]{1,300})\1")
_LIVE_DYNAMIC_RE = re.compile(
    r"(?i)(?:\bfetch\s*\(|\baxios(?:\.[a-z]+)?\s*\(|\bxmlhttprequest\b|"
    r"\$\.ajax\s*\()")
_LIVE_SW_RE = re.compile(
    r"(?i)serviceworker\s*\.\s*register\s*\(\s*(['\"`])([^'\"`\s<>]{1,300})\1")


def _saved_local_file(folder, rel, target):
    """True when a script URL points at a file that is in the saved folder."""
    if not target:
        return False
    low = target.lower()
    if low.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:", "#")):
        return False
    candidates = []
    if low.startswith(("http://", "https://", "//")):
        full = "https:" + target if target.startswith("//") else target
        candidates.append(paths.url_to_relpath(full))
    else:
        try:
            base = "https://saved.invalid/" + rel
            candidates.append(paths.url_to_relpath(urljoin(base, target)))
        except ValueError:
            pass
        try:
            candidates.append(paths.url_to_relpath(
                "https://saved.invalid/" + target.lstrip("/")))
        except ValueError:
            pass
    for candidate in candidates:
        if not candidate or candidate.startswith("../"):
            continue
        if os.path.isfile(os.path.join(folder, *candidate.split("/"))):
            return True
    return False


def _without_comments(ext, text):
    """Remove comments so that examples in notes are not called requests."""
    if ext in (".js", ".mjs", ".cjs"):
        return jsparse.strip_comments(text)
    cleaned = re.sub(r"(?s)<!--.*?-->", " ", text)

    def clean_script(match):
        attrs = match.group(1) or ""
        body = match.group(2) or ""
        if re.search(r"(?i)\bsrc\s*=", attrs):
            return match.group(0)
        return "<script%s>%s</script>" % (attrs, jsparse.strip_comments(body))

    return re.sub(r"(?is)<script\b([^>]*)>(.*?)</script\s*>", clean_script, cleaned)


def _live_request_hints(folder, files, live_host):
    """Plain hints for requests that a saved page may send while it runs."""
    hints = []
    seen = set()

    def add(text, key=""):
        marker = key or text
        if not text or marker in seen or len(hints) >= MAX_LIVE_REQUESTS:
            return False
        seen.add(marker)
        hints.append(text)
        return True

    for rel, ext, raw_text in files:
        text = _without_comments(ext, raw_text)
        lower = text.lower()
        suffix = " (%s)" % rel

        def add_file(item, key=""):
            if not key:
                key = item[:-len(suffix)] if item.endswith(suffix) else item
            return add(item, key)

        def check_target(kind, target, skip_if_saved=True):
            value = target.strip()
            if not value:
                return
            low = value.lower()
            if low.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:", "#")):
                return
            if low.startswith(("http://", "https://", "//")):
                full = "https:" + value if value.startswith("//") else value
                try:
                    host = (urlsplit(full).hostname or "").lower()
                except ValueError:
                    host = ""
                if host in ("localhost", "127.0.0.1", "::1"):
                    return
                if live_host and host == live_host:
                    add_file("%s request to the original site: %s (%s)"
                             % (kind, value, rel))
                else:
                    add_file("%s request to another host: %s (%s)"
                             % (kind, value, rel))
            elif skip_if_saved and _saved_local_file(folder, rel, value):
                return
            else:
                add_file("%s request: %s (%s)" % (kind, value, rel))

        literal_call = False
        xhr_post = False
        for match in _LIVE_WS_RE.finditer(text):
            add_file("WebSocket connection to %s (%s)" % (match.group(2), rel))
        if not _LIVE_WS_RE.search(text) and "websocket" in lower:
            add_file("WebSocket connection (%s)" % rel)
        for match in _LIVE_EVENTS_RE.finditer(text):
            add_file("live event stream %s (%s)" % (match.group(2), rel))
        for match in _LIVE_CALL_RE.finditer(text):
            literal_call = True
            check_target("script", match.group(2))
        for match in _LIVE_XHR_RE.finditer(text):
            literal_call = True
            method = match.group(2).upper()
            if method != "GET":
                xhr_post = True
            check_target("XHR " + method, match.group(4), method == "GET")
        if _LIVE_POST_RE.search(lower) and not xhr_post:
            add_file("script POST request (%s)" % rel)
        for match in _LIVE_FORM_RE.finditer(text):
            action = _LIVE_ACTION_RE.search(match.group(0))
            target = action.group(2).strip() if action else ""
            add_file("form post to %s (%s)" % (target, rel) if target
                     else "form post (%s)" % rel)
        sw_match = _LIVE_SW_RE.search(text)
        if sw_match:
            add_file("service worker %s (%s)" % (sw_match.group(2), rel))
        elif "serviceworker" in lower:
            add_file("service worker (%s)" % rel)
        if not literal_call and _LIVE_DYNAMIC_RE.search(text):
            add_file("script request (%s; the address is built at run time)" % rel,
                     "script request built at run time")
    return hints


def _first_page(folder):
    for name in ("index.html", "index.htm"):
        if os.path.isfile(os.path.join(folder, name)):
            return name
    for root, dirs, names in os.walk(folder):
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        for name in sorted(names):
            if name.lower().endswith((".html", ".htm")):
                return os.path.relpath(os.path.join(root, name), folder).replace(os.sep, "/")
    return ""


def _first_media(folder):
    for root, dirs, names in os.walk(folder):
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        for name in sorted(names):
            if os.path.splitext(name)[1].lower() in _MEDIA_EXTS:
                return os.path.relpath(os.path.join(root, name), folder).replace(os.sep, "/")
    return ""


def _has_game(folder, text):
    for root, dirs, names in os.walk(folder):
        dirs[:] = [name for name in dirs if not name.startswith(".")]
        for name in names:
            ext = os.path.splitext(name)[1].lower()
            if ext in _GAME_EXTS or name.lower() in ("game.js", "game.data"):
                return True
    return any(token in text for token in ("unityloader", "webglbuild", "unityweb"))


def _spa_signal(html):
    tokens = (
        "__next_data__", "__nuxt__", "ng-version", "data-reactroot",
        'id="root"', "id='root'", 'id="app"', "id='app'",
        "createbrowserrouter", "vue-router", "react-router",
    )
    return any(token in html for token in tokens)


def _first_python(folder):
    """The first Python file Custom code can run, or an empty string."""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return ""
    for name in ("server.py", "app.py", "main.py"):
        if name in names and code_runner.check_script(folder, name)[1] == "":
            return name
    for name in names:
        if (name.lower().endswith(".py") and not name.startswith(".")
                and os.path.isfile(os.path.join(folder, name))
                and code_runner.check_script(folder, name)[1] == ""):
            return name
    return ""


def recommend(folder, profile_dir=PROFILE_DIR, preferred=""):
    """Suggest one template. It only reads local files and never starts a server."""
    folder = os.path.abspath(os.path.expanduser(str(folder or "")))
    if not os.path.isdir(folder):
        raise ValueError("That folder is not there.")
    marker = _read_json(os.path.join(folder, ".sitegrab"))
    saved = bool(marker)
    readonly = marker.get("read_only") is True
    saved_url = _live_url(str(marker.get("url") or ""))
    live_host = (urlsplit(str(marker.get("url") or "")).hostname or "").lower()
    text, html, files = _scan_folder(folder)
    live_requests = _live_request_hints(folder, files, live_host)
    start = str(marker.get("start") or "").replace("\\", "/").strip()
    if not start or not os.path.isfile(os.path.join(folder, *start.split("/"))):
        start = _first_page(folder)
    has_page = bool(start)
    media_start = _first_media(folder)
    game = _has_game(folder, text)
    spa = _spa_signal(html or text)
    manifest = _read_json(os.path.join(folder, "manifest.json"))
    entries = manifest.get("entries") if isinstance(manifest.get("entries"), dict) else {}
    failed = 0
    for raw in entries.values():
        if isinstance(raw, dict) and raw.get("status") == "failed":
            failed += 1
    websocket = bool(re.search(r"\bwebsocket\b|\bnew\s+websocket\b", text))
    post_form = bool(re.search(r"<form\b[^>]*method\s*=\s*['\"]?post", text)) or \
        bool(re.search(r"method\s*=\s*['\"]post['\"]", text))
    post_script = bool(re.search(
        r"(?:\.open\s*\(\s*['\"]post['\"]|axios\.post\s*\(|"
        r"fetch\s*\([^)]*method\s*:\s*['\"]post['\"]|"
        r"method\s*:\s*['\"]post['\"])", text))
    external = []
    for match in re.findall(
            r"(?:fetch|axios(?:\.get)?|\$\.get(?:json)?|\$\.ajax|\.open)\s*\(\s*"
            r"['\"`](https?://[^'\"`]+)['\"`]", text):
        host = (urlsplit(match).hostname or "").lower()
        if host and host != live_host and host not in ("localhost", "127.0.0.1", "::1"):
            external.append(match)
    external_form = re.findall(
        r"<form\b[^>]*action\s*=\s*['\"](https?://[^'\"]+)['\"]", text)
    api_call = bool(re.search(
        r"(?:fetch|axios(?:\.get)?|\$\.get(?:json)?|\$\.ajax|\.open)\s*\(\s*"
        r"['\"`]([^'\"`]+)['\"`]", text)) and bool(re.search(
        r"(?:/api/|/ajax/|/graphql|/wp-json/|/cgi-bin/)", text))
    auth = bool(re.search(
        r"type\s*=\s*['\"]password['\"]|sign\s*in|log\s*in|/login\b|/signin\b",
        html or text))
    service_worker = "serviceworker" in text

    python_start = _first_python(folder)
    if ((not has_page and not media_start and not game and python_start)
            or (preferred == "code" and python_start)):
        return {
            "template": "code",
            "likely": "code",
            "start": python_start,
            "target": "",
            "needs_live": False,
            "message": "",
            "reason": ("This folder has a Python file. The Custom code template "
                       "can run %s in a sandbox." % python_start),
            "network": "The check read local files only.",
            "evidence": ["python file"],
            "hint": CHECK_HINT,
            "live_requests": live_requests,
        }
    if not has_page and not media_start and not game:
        return {
            "template": "live-only",
            "likely": "live-only",
            "start": "",
            "target": saved_url,
            "needs_live": True,
            "message": NEEDS_LIVE,
            "reason": NEEDS_LIVE + " This folder has no page or media file to serve. "
                      "Open the live site instead.",
            "network": "No saved start page was found.",
            "evidence": ["no start page"],
            "hint": CHECK_HINT,
            "live_requests": live_requests,
        }

    if readonly:
        return {
            "template": "files",
            "likely": "files",
            "start": start or media_start,
            "target": "",
            "needs_live": False,
            "message": "",
            "read_only": True,
            "reason": "This folder is a read-only copy. Links and forms do not work. "
                      "The Files template can serve it from this Mac.",
            "network": "The copy is saved on this Mac.",
            "evidence": ["read-only copy"],
            "hint": CHECK_HINT,
            "live_requests": live_requests,
        }

    if websocket:
        choice, reason = "live-only", (
            NEEDS_LIVE + " This page keeps a live connection open, so open the live site.")
        evidence = ["live connection"]
    elif post_script:
        choice, reason = "live-only", (
            NEEDS_LIVE + " This page sends data with a live request. A local server cannot "
            "take the place of the site's backend, so open the live site to send it.")
        evidence = ["live POST request"]
    elif api_call and not saved:
        choice, reason = "live-only", (
            NEEDS_LIVE + " This page asks another part of the site for data. Without a saved "
            "copy of that backend, open the live site.")
        evidence = ["live data request"]
    elif external or external_form:
        choice, reason = "live-only", (
            NEEDS_LIVE + " This page asks another host for data, so open the live site.")
        evidence = ["another host"]
    elif saved and auth:
        choice, reason = "relay-auth", (
            "This saved site asks for a sign-in. A cookies file can let the live relay read "
            "the private files; open the live site if the page must send a form.")
        evidence = ["sign-in page"]
    elif auth:
        choice, reason = "live-only", (
            NEEDS_LIVE + " This folder has a sign-in page. A saved copy cannot sign in, "
            "so open the live site.")
        evidence = ["sign-in page"]
    elif post_form:
        choice, reason = "forms", (
            "This page has a form. You can read it locally; a submit gets a local "
            "\"not sent\" reply.")
        evidence = ["form"]
    elif saved and (failed or api_call or service_worker):
        choice = "relay-spa" if spa else "relay"
        reason = (
            "This saved site still asks for files from its own server. The live relay can "
            "fill them while you are online.")
        evidence = ["saved site", "%d missing file(s)" % failed if failed else "own data request"]
    elif saved and has_page:
        choice = "spa" if spa else "files"
        reason = (
            "This folder is a saved site with its start page. The Files template can serve "
            "it from this Mac.")
        evidence = ["saved site"]
    elif game:
        choice, reason = "game", (
            "This folder has game files. The Game files template can serve WASM, models "
            "and sound.")
        evidence = ["game files"]
    elif media_start and not has_page:
        choice, reason = "media", (
            "This folder has media files. The Media files template can serve video, audio "
            "or PDF files with range requests.")
        evidence = ["media files"]
    elif spa:
        choice, reason = "spa", (
            "This page looks like a single-page app. Clean addresses should go back to "
            "index.html.")
        evidence = ["single-page app"]
    elif post_form:
        choice, reason = "forms", (
            "This page has a form. You can read it locally; the form will not send.")
        evidence = ["form"]
    else:
        choice, reason = "files", (
            "This folder has a start page. The Files template can serve it from this Mac.")
        evidence = ["start page"]

    viewer = TEMPLATE_BY_ID.get(choice, {}).get("mode") in ("files", "relay")
    result = {
        "template": choice,
        "likely": choice,
        "start": (start or media_start) if viewer else "",
        "target": saved_url if choice == "live-only" else "",
        "needs_live": choice == "live-only",
        "message": NEEDS_LIVE if choice == "live-only" else "",
        "reason": reason,
        "network": ("The saved site still lists %d file(s) that did not download." % failed
                    if failed else
                    "The saved page asks its own server for data."
                    if saved and (api_call or service_worker)
                    else "The page asks its own server for data."
                    if (api_call or service_worker)
                    else "No extra live files were found in the saved page." if saved
                    else "The check read local files only."),
        "evidence": evidence,
        "hint": CHECK_HINT,
        "live_requests": live_requests,
    }
    return result


class ServerManager:
    """Keeps the saved profiles and the running local servers for one app."""

    def __init__(self, directory=PROFILE_DIR):
        self.directory = os.path.abspath(os.path.expanduser(directory))
        self.log_dir = os.path.join(self.directory, "logs")
        self.running = {}
        self.lock = threading.RLock()

    def profiles(self):
        with self.lock:
            return load_profiles(self.directory)

    def profile(self, file_name):
        for profile in self.profiles():
            if profile.get("file") == file_name:
                return profile
        raise ValueError("That server is not in the list.")

    def save(self, values):
        with self.lock:
            profile = parse_values(values)
            if profile.get("errors"):
                raise ValueError(profile.get("error") or "The server fields are not valid.")
            return save_profile(profile, self.directory)

    def using_folder(self, folder):
        """Saved servers that use this folder or a folder inside it."""
        text = str(folder or "").strip()
        if not text:
            return []
        root = os.path.realpath(os.path.expanduser(text))
        self._prune_dead()
        with self.lock:
            running = dict(self.running)
        items = []
        seen = set()
        for profile in self.profiles():
            if profile.get("mode") == "open":
                continue
            file_name = str(profile.get("file") or "")
            entry = running.get(file_name)
            folders = [profile.get("folder") or ""]
            if entry is not None:
                folders.append(entry.get("folder") or "")
            if not any(_folder_in_tree(item, root) for item in folders):
                continue
            seen.add(file_name)
            items.append({
                "file": file_name,
                "name": profile.get("name") or file_name,
                "folder": profile.get("folder") or "",
                "mode": profile.get("mode") or "",
                "running": bool(entry is not None
                                and entry.get("kind") != "open"),
            })
        for file_name, entry in running.items():
            if file_name in seen or not entry.get("folder"):
                continue
            if _folder_in_tree(entry.get("folder"), root):
                items.append({
                    "file": file_name,
                    "name": entry.get("name") or file_name,
                    "folder": entry.get("folder") or "",
                    "mode": "",
                    "running": True,
                })
        return items

    def matching_profiles(self, folder):
        """Saved profiles that use this exact folder, newest first."""
        text = str(folder or "").strip()
        if not text:
            return []
        root = os.path.realpath(os.path.expanduser(text))
        items = []
        for profile in self.profiles():
            item_folder = str(profile.get("folder") or "").strip()
            if not item_folder or not os.path.isabs(os.path.expanduser(item_folder)):
                continue
            if os.path.realpath(os.path.expanduser(item_folder)) == root:
                items.append(profile)
        items.sort(key=lambda item: item.get("modified") or 0, reverse=True)
        return items

    def adopt_folder(self, file_name, folder):
        """Point a saved profile at its moved folder and keep its settings."""
        with self.lock:
            profile = self.profile(file_name)
            wanted = os.path.abspath(os.path.expanduser(str(folder or "")))
            self.save(profile_values(profile, folder=wanted))
            return self.profile(profile.get("file"))

    def profile_for_folder(self, folder, preferred=""):
        """The saved server for this exact folder, or None.

        A saved site can name one server profile. If its folder moved and the
        old folder is gone, the profile follows the site. If it has no name
        yet, a running profile wins, then the most recently changed one.
        """
        shown = os.path.abspath(os.path.expanduser(str(folder or "").strip()))
        if not str(folder or "").strip() or not os.path.isdir(shown):
            return None
        root = os.path.realpath(shown)
        self._prune_dead()
        with self.lock:
            running = dict(self.running)
        wanted = os.path.basename(str(preferred or "").strip())
        items = self.matching_profiles(root)
        preferred_item = None
        if wanted and not any(item.get("file") == wanted for item in items):
            for profile in self.profiles():
                if profile.get("file") == wanted:
                    preferred_item = profile
                    break
        if wanted and preferred_item is not None:
            old_folder = str(preferred_item.get("folder") or "").strip()
            stale = True
            if old_folder and os.path.isabs(os.path.expanduser(old_folder)):
                stale = not os.path.isdir(os.path.expanduser(old_folder))
            if stale:
                try:
                    return self.adopt_folder(wanted, shown)
                except ValueError:
                    pass
        if not items:
            return None
        for profile in items:
            if wanted and profile.get("file") == wanted:
                return profile
        for profile in items:
            entry = running.get(profile.get("file"))
            if entry is not None and entry.get("kind") != "open":
                return profile
        return items[0]

    def delete(self, file_name):
        self.stop(file_name)
        with self.lock:
            return delete_profile(file_name, self.directory)

    def _prune_dead(self):
        """Drop entries whose program stopped, and remove their leftovers."""
        dead = []
        with self.lock:
            for file_name, entry in list(self.running.items()):
                if entry.get("kind") in ("command", "code"):
                    server = entry.get("server")
                    if server is None or server.poll() is not None:
                        dead.append(self.running.pop(file_name))
        for entry in dead:
            stop_running(entry)
        return dead

    def start(self, file_name, relay=None):
        self._prune_dead()
        profile = self.profile(file_name)
        effective = profile
        wanted_relay = None
        if profile.get("mode") in ("files", "relay"):
            wanted_relay = (profile.get("mode") == "relay"
                            if relay is None else bool(relay))
            if wanted_relay != (profile.get("mode") == "relay"):
                effective = dict(profile)
                effective["mode"] = "relay" if wanted_relay else "files"
        with self.lock:
            current = self.running.get(file_name)
        if current is not None:
            changed = False
            try:
                modified = os.path.getmtime(os.path.join(self.directory, file_name))
                changed = modified > float(current.get("started") or 0)
            except (OSError, ValueError):
                changed = False
            if not changed and current.get("relay") != wanted_relay:
                changed = True
            if not changed:
                return self.serialize(profile, current)
            self.stop(file_name)
        check = self.check_profile(effective)
        entry = start_profile(effective, self.log_dir)
        entry["file"] = file_name
        entry["name"] = profile.get("name") or file_name
        entry["folder"] = profile.get("folder") or ""
        entry["started"] = time.time()
        entry["relay"] = wanted_relay
        entry["warning"] = ((check.get("message") or NEEDS_LIVE)
                            if check.get("needs_live") else "")
        if entry.get("kind") != "open":
            with self.lock:
                self.running[file_name] = entry
        return self.serialize(profile, entry)

    def check_profile(self, profile):
        """Run the local check before a Files or Live relay server starts."""
        if profile.get("mode") not in ("files", "relay"):
            return {}
        folder = str(profile.get("folder") or "")
        if not folder or not os.path.isdir(folder):
            return {}
        try:
            return recommend(folder, self.directory)
        except (OSError, ValueError):
            return {}

    def stop(self, file_name):
        with self.lock:
            entry = self.running.pop(file_name, None)
        stop_running(entry)
        return {"ok": True}

    def stop_all(self):
        with self.lock:
            entries = list(self.running.values())
            self.running.clear()
        for entry in entries:
            stop_running(entry)

    def open(self, file_name):
        self._prune_dead()
        with self.lock:
            entry = self.running.get(file_name)
        if entry is None:
            raise ValueError("Start that server first.")
        if not entry.get("url"):
            raise ValueError("This server has no address to open.")
        if not open_url(entry["url"]):
            raise ValueError("Could not open the browser.")
        return {"ok": True, "url": entry["url"]}

    def serialize(self, profile, entry=None):
        item = {key: profile.get(key, "") for key in PROFILE_KEYS}
        item["read_only"] = (bool(profile.get("read_only"))
                             or _is_readonly_copy(profile.get("folder")))
        item["file"] = profile.get("file", "")
        item["error"] = profile.get("error", "")
        item["profile_port"] = profile.get("port", 0)
        item["running"] = entry is not None
        item["status"] = "Running on this Mac" if entry is not None else "Stopped"
        if entry is not None:
            item["url"] = entry.get("url", "")
            item["port"] = entry.get("port") or profile.get("port") or 0
            item["kind"] = entry.get("kind", "")
            item["started"] = entry.get("started", 0)
            item["warning"] = entry.get("warning", "")
            if entry.get("kind") in ("command", "code"):
                log_path = entry.get("log") or ""
                item["log"] = (_tail_from_path(log_path) if log_path
                               else read_log_tail(profile.get("name") or "",
                                                  self.log_dir))
            else:
                item["log"] = ""
        else:
            item["url"] = ""
            item["kind"] = ""
            item["started"] = 0
            item["warning"] = ""
            if profile.get("mode") in ("command", "code"):
                item["log"] = read_log_tail(profile.get("name") or "",
                                            self.log_dir)
            else:
                item["log"] = ""
        return item

    def status(self):
        self._prune_dead()
        with self.lock:
            running = dict(self.running)
        items = []
        for profile in self.profiles():
            items.append(self.serialize(profile, running.get(profile.get("file"))))
        return {
            "templates": template_examples(),
            "servers": items,
            "profile_dir": self.directory,
        }
