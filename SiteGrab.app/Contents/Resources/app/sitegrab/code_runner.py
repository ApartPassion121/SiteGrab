"""Run one small Python server file for Custom code in an OS sandbox.

On macOS, ``sandbox-exec`` lets the file read its folder and system files,
write only its log and a private temp folder, and listen on localhost. The
process also sets its own CPU time, log size and open-file limits before
the file starts.
"""

from __future__ import annotations

import os
import shutil
import sys

MAX_SOURCE_BYTES = 100_000
CPU_SECONDS = 30
LOG_BYTES = 1_000_000
MAX_OPEN_FILES = 128
STARTER_NAME = "server.py"


def starter_server_text():
    """A small Python web server that serves the folder it is in."""
    return '''#!/usr/bin/env python3
"""Starter web server for this folder. SiteGrab runs it in a sandbox."""

import os
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main():
    port = int(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PORT", "8000"))
    folder = os.environ.get("SITEGRAB_FOLDER") or os.path.dirname(os.path.abspath(__file__))
    handler = partial(Handler, directory=folder)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    print("Serving %s at http://127.0.0.1:%d/" % (folder, port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
'''


def write_starter_server(folder):
    """Write a starter server.py in folder. Returns (path, created)."""
    text = str(folder or "").strip()
    if not text:
        raise ValueError("Choose a folder first.")
    folder_path = os.path.realpath(os.path.abspath(os.path.expanduser(text)))
    if not os.path.isdir(folder_path):
        raise ValueError("That folder is not there.")
    path = os.path.join(folder_path, STARTER_NAME)
    if os.path.lexists(path):
        return path, False
    try:
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(starter_server_text())
    except FileExistsError:
        return path, False
    except OSError as exc:
        raise ValueError("Cannot write %s: %s" % (STARTER_NAME, exc)) from exc
    return path, True


def _size_text(size):
    """A short size such as 100 KB or 1 MB."""
    if size >= 1_000_000:
        value, unit = size / 1_000_000.0, "MB"
    elif size >= 1_000:
        value, unit = size / 1_000.0, "KB"
    else:
        return "%d bytes" % size
    if value == int(value):
        return "%d %s" % (int(value), unit)
    return "%.1f %s" % (value, unit)


def limits_note():
    """One plain note about the Custom code limits, for the page and docs."""
    return (
        "The Python file must be plain UTF-8 text and %s or smaller. "
        "It can read its folder and system files. Each run gets a private "
        "temp folder that it can write in; SiteGrab removes that folder on "
        "Stop. It cannot write files in its folder. On macOS it runs under a "
        "sandbox: it can write only its log and the temp folder, cannot "
        "start other programs, and can use the network only to listen on "
        "127.0.0.1. On Linux it needs bwrap (bubblewrap): it gets a "
        "read-only folder view, but it can start other programs and use "
        "any network address. It gets %d seconds of CPU time, %s of log "
        "output and %d open files. There is no memory cap. The code is "
        "yours; read it before you run it."
        % (_size_text(MAX_SOURCE_BYTES), CPU_SECONDS,
           _size_text(LOG_BYTES), MAX_OPEN_FILES)
    )


def _quote(value):
    """A quoted string for a macOS sandbox profile."""
    text = str(value)
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def find_sandbox():
    """Return (kind, path) for the OS sandbox, or None when it is absent."""
    if sys.platform == "darwin":
        path = "/usr/bin/sandbox-exec"
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return ("mac", path)
        return None
    if sys.platform.startswith("linux"):
        path = shutil.which("bwrap") or ""
        if path:
            return ("bwrap", path)
    return None


def python_executable():
    """The real Python program to run inside the sandbox."""
    exe = os.path.realpath(sys.executable) if sys.executable else ""
    if sys.platform == "darwin" and exe:
        # A framework Python can re-exec Python.app, and the sandbox must
        # allow that exact program. Start the app binary directly instead.
        prefix = os.path.realpath(sys.prefix or "")
        app = os.path.join(prefix, "Resources", "Python.app", "Contents",
                           "MacOS", "Python")
        if os.path.isfile(app) and os.access(app, os.X_OK):
            return os.path.realpath(app)
    if exe and os.path.isfile(exe):
        return exe
    found = shutil.which("python3") or ""
    return os.path.realpath(found) if found else ""


def check_script(folder, rel):
    """Check one Python file inside a folder. Returns (rel, error)."""
    text = str(rel or "").strip().replace("\\", "/")
    if not text:
        return "", "A Custom code profile needs a Python file, for example server.py."
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return "", "The Python file must stay inside the folder."
    text = "/".join(parts)
    if not text.lower().endswith(".py"):
        return "", "The custom code file must end in .py."
    folder_text = str(folder or "").strip()
    if not folder_text:
        return "", "A Custom code profile needs a folder and a Python file."
    folder_path = os.path.realpath(os.path.abspath(os.path.expanduser(folder_text)))
    if not os.path.isdir(folder_path):
        return "", "The Python file is not in the folder: %s." % text
    candidate = os.path.join(folder_path, *parts)
    real = os.path.realpath(candidate)
    try:
        inside = os.path.commonpath([folder_path, real]) == folder_path
    except ValueError:
        inside = False
    if not inside:
        return "", "The Python file must stay inside the folder."
    if not os.path.isfile(real):
        return "", "The Python file is not in the folder: %s." % text
    try:
        size = os.path.getsize(real)
    except OSError as exc:
        return "", "Cannot read the Python file: %s" % exc
    if size == 0:
        return "", "The Python file is empty."
    if size > MAX_SOURCE_BYTES:
        return "", ("The Python file must be %s or smaller."
                    % _size_text(MAX_SOURCE_BYTES))
    try:
        with open(real, "rb") as handle:
            raw = handle.read(MAX_SOURCE_BYTES + 1)
        body = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return "", "The Python file must be plain UTF-8 text."
    if "\x00" in body:
        return "", "The Python file must be plain UTF-8 text."
    return text, ""


def _bootstrap():
    """Small Python program that sets limits, then runs the user's file."""
    limits = [
        ("RLIMIT_CORE", 0),
        ("RLIMIT_CPU", int(CPU_SECONDS)),
        ("RLIMIT_FSIZE", int(LOG_BYTES)),
        ("RLIMIT_NOFILE", int(MAX_OPEN_FILES)),
    ]
    lines = [
        "import os, runpy, resource, sys",
        "cwd = os.getcwd()",
        "sys.path[:] = [p for p in sys.path if p not in ('', cwd)]",
        "for name, value in %r:" % (limits,),
        "    try:",
        "        resource.setrlimit(getattr(resource, name), (value, value))",
        "    except (AttributeError, OSError, ValueError):",
        "        pass",
        "path = sys.argv[1]",
        "sys.argv = [path] + sys.argv[2:]",
        "runpy.run_path(path, run_name='__main__')",
    ]
    return "\n".join(lines)


def _mac_profile(folder, python, log_path, temp_dir):
    """A narrow macOS sandbox: read-only folder, one temp folder, localhost."""
    folder = os.path.realpath(folder)
    python = os.path.realpath(python)
    log_path = os.path.realpath(log_path)
    temp_dir = os.path.realpath(temp_dir)
    prefix = os.path.realpath(sys.prefix or "")
    reads = ["/System", "/usr", "/Library", "/private/var/db/dyld",
             "/private/etc"]
    if prefix and prefix not in reads:
        reads.append(prefix)
    read_rules = " ".join("(subpath %s)" % _quote(path)
                          for path in reads if os.path.exists(path))
    parents = set()
    for start in (folder, python, prefix or folder, log_path, temp_dir):
        parent = os.path.dirname(start)
        while parent and parent != "/":
            parents.add(parent)
            parent = os.path.dirname(parent)
    metadata = " ".join(
        ["(literal %s)" % _quote("/")]
        + ["(literal %s)" % _quote(path) for path in sorted(parents)]
        + ["(literal %s)" % _quote(python),
           "(literal %s)" % _quote(log_path),
           "(literal %s)" % _quote(temp_dir)]
    )
    devices = " ".join("(literal %s)" % _quote(path) for path in
                       ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom"))
    return """(version 1)
(deny default)
(allow process-exec (literal %s))
(allow file-read-metadata %s (subpath %s) %s (subpath %s) %s)
(allow file-read* (literal %s) (literal %s) (subpath %s) %s (subpath %s) %s)
(allow file-write* (literal %s) (subpath %s) %s)
(allow sysctl-read)
(allow mach-lookup)
(allow network-bind (local ip "localhost:*"))
(allow network-inbound (local ip "localhost:*"))
""" % (_quote(python), metadata, _quote(folder), read_rules,
       _quote(temp_dir), devices,
       _quote("/"), _quote(python), _quote(folder), read_rules,
       _quote(temp_dir), devices,
       _quote(log_path), _quote(temp_dir), devices)


def build_command(folder, rel, port, sandbox, log_path, temp_dir):
    """Return (argv, env, profile_path) to start one sandboxed Python file."""
    kind, launcher = sandbox
    python = python_executable()
    if not python:
        raise ValueError("Python was not found for Custom code.")
    folder = os.path.realpath(os.path.abspath(os.path.expanduser(str(folder))))
    parts = [part for part in str(rel or "").replace("\\", "/").split("/")
             if part not in ("", ".")]
    rel = "/".join(parts)
    log_path = os.path.realpath(log_path)
    temp_dir = os.path.realpath(os.path.abspath(os.path.expanduser(str(temp_dir or ""))))
    if not temp_dir or not os.path.isdir(temp_dir):
        raise ValueError("The private temp folder is not there.")
    port = str(int(port))
    bootstrap = _bootstrap()
    seen_temp = temp_dir if kind == "mac" else "/tmp"
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": folder,
        "TMPDIR": seen_temp,
        "TMP": seen_temp,
        "TEMP": seen_temp,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PORT": port,
        "SITEGRAB_PORT": port,
        "SITEGRAB_FOLDER": folder,
    }
    if kind == "mac":
        profile_path = log_path + ".sb"
        with open(profile_path, "w", encoding="utf-8") as handle:
            handle.write(_mac_profile(folder, python, log_path, temp_dir))
        script = os.path.join(folder, *rel.split("/"))
        argv = [launcher, "-f", profile_path, python, "-I", "-S", "-B", "-u",
                "-c", bootstrap, script, port]
        return argv, env, profile_path
    # Linux bubblewrap: a private read-only view of the folder at /work,
    # and a private writable temp folder from this run at /tmp.
    # bwrap shares the host network here, so this does not limit other hosts.
    args = [launcher, "--die-with-parent", "--unshare-all", "--share-net",
            "--new-session", "--clearenv", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp"]
    roots = ["/usr", "/lib", "/lib64", "/bin", "/etc"]
    for source in roots:
        if os.path.exists(source):
            args += ["--ro-bind", source, source]
    prefix = os.path.realpath(sys.prefix or "")
    if (prefix and os.path.exists(prefix)
            and not any(prefix == root or prefix.startswith(root + os.sep)
                        for root in roots)):
        args += ["--ro-bind", prefix, prefix]
    args += ["--ro-bind", folder, "/work", "--bind", temp_dir, "/tmp",
             "--chdir", "/work"]
    env["HOME"] = "/work"
    env["TMPDIR"] = "/tmp"
    env["TMP"] = "/tmp"
    env["TEMP"] = "/tmp"
    env["SITEGRAB_FOLDER"] = "/work"
    for key in ("PATH", "HOME", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL",
                "PORT", "SITEGRAB_PORT", "SITEGRAB_FOLDER"):
        args += ["--setenv", key, env[key]]
    argv = args + [python, "-I", "-S", "-B", "-u", "-c", bootstrap,
                   "/work/" + rel, port]
    return argv, env, ""
