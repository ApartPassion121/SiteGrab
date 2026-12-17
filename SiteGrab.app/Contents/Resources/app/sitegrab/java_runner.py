"""Compile and run one small Java exercise under an OS sandbox."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile

MAX_SOURCE = 100_000
MAX_OUTPUT = 200_000
COMPILE_SECONDS = 5
RUN_SECONDS = 2
CLASS_RE = re.compile(r"\bclass\s+([A-Za-z_$][\w$]*)")
METHOD_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\s*\(")
PACKAGE_RE = re.compile(r"(?m)^\s*package\s+[\w.]+\s*;\s*")


class RunnerError(Exception):
    pass


def _java_home():
    home = os.environ.get("JAVA_HOME") or ""
    if home and os.path.isfile(os.path.join(home, "bin", "javac")):
        return home
    if sys.platform == "darwin":
        try:
            done = subprocess.run(["/usr/libexec/java_home"],
                                  capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            done = None
        if done is not None and done.returncode == 0:
            candidate = (done.stdout or "").strip()
            if candidate and os.path.isfile(os.path.join(candidate, "bin", "javac")):
                return candidate
    return ""


def find_tools():
    """Return (java, javac, sandbox, sandbox_kind), or None when absent."""
    home = _java_home()
    if home:
        java = os.path.join(home, "bin", "java")
        javac = os.path.join(home, "bin", "javac")
    else:
        java = shutil.which("java") or ""
        javac = shutil.which("javac") or ""
    if not java or not javac or not os.path.isfile(java) or not os.path.isfile(javac):
        return None
    java = os.path.realpath(java)
    javac = os.path.realpath(javac)
    if sys.platform == "darwin":
        sandbox = "/usr/bin/sandbox-exec"
        if not os.path.isfile(sandbox):
            return None
        return java, javac, sandbox, "mac"
    if sys.platform.startswith("linux"):
        sandbox = shutil.which("bwrap") or ""
        if not sandbox:
            return None
        return java, javac, sandbox, "bwrap"
    return None


def _mac_profile(work, executable, jdk_home):
    quoted = os.path.realpath(work)
    program = os.path.realpath(executable)
    jdk = os.path.realpath(jdk_home) if jdk_home else ""
    reads = ["/System", "/usr/lib", "/usr/share", "/Library/Java"]
    if jdk and jdk not in reads:
        reads.append(jdk)
    read_rules = " ".join('(subpath "%s")' % os.path.realpath(path)
                          for path in reads if os.path.exists(path))
    # Narrow metadata reads. A global rule lets code probe any path on the
    # disk, even when the file contents stay closed.
    # JVM startup stats /Library and the folders above the work dir. It
    # does not need to probe /Users or other home folders.
    parents = []
    parent = os.path.dirname(quoted)
    while parent and parent != "/":
        parents.append('(literal "%s")' % parent)
        parent = os.path.dirname(parent)
    metadata_rules = (read_rules + ' (subpath "/Library") (literal "/")'
                      ' (literal "/etc") (literal "/private/etc") '
                      + " ".join(parents) + ' (subpath "%s")' % quoted)
    return """(version 1)
(deny default)
(allow process-fork)
(allow process-exec (literal "%s"))
(allow file-read-metadata %s)
(allow file-read* (literal "/") %s
    (literal "/dev/null") (literal "/dev/zero")
    (literal "/dev/random") (literal "/dev/urandom")
    (literal "/dev/dtracehelper") (subpath "%s"))
(allow file-write* (subpath "%s")
    (literal "/dev/null") (literal "/dev/zero") (literal "/dev/random")
    (literal "/dev/urandom") (literal "/dev/dtracehelper"))
(allow sysctl-read)
(allow mach-lookup)
(deny network*)
    """ % (program, metadata_rules, read_rules, quoted, quoted)


def _bwrap_command(work, command, bwrap="bwrap", jdk_home=""):
    """A best-effort Linux sandbox with no network and a private work folder."""
    args = [bwrap, "--die-with-parent", "--unshare-all", "--clearenv",
            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
    roots = []
    for source in ("/usr", "/lib", "/lib64", "/etc/ld.so.cache",
                   "/etc/alternatives"):
        if os.path.exists(source):
            real = os.path.realpath(source)
            roots.append(real)
            args += ["--ro-bind", source, source]
    if jdk_home and os.path.exists(jdk_home):
        real_jdk = os.path.realpath(jdk_home)
        if not any(real_jdk == root or real_jdk.startswith(root + os.sep)
                   for root in roots):
            args += ["--ro-bind", real_jdk, real_jdk]
    args += ["--bind", work, "/work", "--chdir", "/work",
             "--setenv", "PATH", "/usr/bin:/bin",
             "--setenv", "HOME", "/work", "--setenv", "TMPDIR", "/work",
             "--setenv", "LANG", "C.UTF-8", "--setenv", "LC_ALL", "C.UTF-8"]
    return args + command


def _tools_command(tools, work, command, kind):
    java, javac, sandbox, sandbox_kind = tools
    program = javac if kind == "compile" else java
    jdk_home = os.path.dirname(os.path.dirname(java))
    if sandbox_kind == "mac":
        profile_path = os.path.join(work, "sitegrab.sb")
        with open(profile_path, "w", encoding="utf-8") as handle:
            handle.write(_mac_profile(work, program, jdk_home))
        return [sandbox, "-f", profile_path] + command
    mapped = []
    for item in command:
        if item == work:
            item = "/work"
        elif item.startswith(work + os.sep):
            item = "/work" + item[len(work):]
        elif item.startswith(("-Djava.io.tmpdir=" + work,
                              "-Duser.home=" + work)):
            key, _, _ = item.partition("=")
            item = key + "=/work"
        mapped.append(item)
    return _bwrap_command(work, mapped, sandbox, jdk_home)


def _run(command, work, timeout, home=None, stdin_text=None):
    home = home or work
    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": home,
        "TMPDIR": home,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    stdout_path = os.path.join(work, ".sitegrab-stdout")
    stderr_path = os.path.join(work, ".sitegrab-stderr")
    options = {
        "cwd": work,
        "stdout": None,
        "stderr": None,
        "timeout": timeout,
        "env": environment,
    }
    if stdin_text is None:
        options["stdin"] = subprocess.DEVNULL
    else:
        options["input"] = stdin_text.encode("utf-8")
    with open(stdout_path, "wb") as stdout_file, open(stderr_path, "wb") as stderr_file:
        options["stdout"] = stdout_file
        options["stderr"] = stderr_file
        done = subprocess.run(command, **options)
    with open(stdout_path, "rb") as handle:
        stdout = handle.read(MAX_OUTPUT + 1).decode("utf-8", "replace")
    with open(stderr_path, "rb") as handle:
        stderr = handle.read(MAX_OUTPUT + 1).decode("utf-8", "replace")
    if len(stdout) > MAX_OUTPUT:
        stdout = stdout[:MAX_OUTPUT] + "\n... output cut ..."
    if len(stderr) > MAX_OUTPUT:
        stderr = stderr[:MAX_OUTPUT] + "\n... output cut ..."
    return done.returncode, stdout, stderr


def _split_imports(code):
    imports = []
    body = []
    for line in code.splitlines():
        if re.match(r"^\s*import\s+[\w.*]+\s*;\s*$", line):
            imports.append(line.strip())
        else:
            body.append(line)
    return imports, "\n".join(body)


def _class_name(code, fallback):
    match = CLASS_RE.search(code or "")
    return match.group(1) if match else fallback


def _java_source(spec, code):
    code = PACKAGE_RE.sub("", code or "")
    class_name = _class_name(code, str(spec.get("class_name") or "Solution"))
    if CLASS_RE.search(code):
        return class_name, code
    imports, body = _split_imports(code)
    method = str(spec.get("method") or "answer")
    signature = str(spec.get("signature") or "").strip()
    signature = re.sub(r"\s*\{.*$", "", signature).strip()
    if not signature:
        signature = "public Object %s()" % method
    if not re.search(r"\b%s\s*\(" % re.escape(method), body):
        body = "%s {\n%s\n}" % (signature, body)
    source = "\n".join(imports + ["public class %s {" % class_name, body, "}"])
    return class_name, source


def _java_literal(value, kind):
    text = str(value or "").strip()
    clean_kind = kind.replace(" ", "")
    if kind == "String":
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
            return text if text[0] == '"' else json.dumps(text[1:-1])
        return json.dumps(text)
    if kind == "char":
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
            return "'%s'" % text[1:-1].replace("\\", "\\\\").replace("'", "\\'")
        return "'%s'" % text.replace("\\", "\\\\").replace("'", "\\'")
    if clean_kind.endswith("[]") and text.startswith("[") and text.endswith("]"):
        item_type = clean_kind[:-2]
        items = [item.strip() for item in text[1:-1].split(",") if item.strip()]
        values = ", ".join(_java_literal(item, item_type) for item in items)
        return "new %s[]{%s}" % (item_type, values)
    if kind in ("boolean", "Boolean"):
        return "true" if text.lower() == "true" else "false"
    if text in ("null", "true", "false"):
        return text
    if re.match(r"^-?\d+(?:\.\d+)?[fFdDlL]?$", text):
        return text
    return json.dumps(text)


def _display_expression(value, return_type):
    if return_type.endswith("[]"):
        return "java.util.Arrays.toString(%s)" % value
    return "String.valueOf(%s)" % value


def _expected_expression(expected, return_type):
    return _java_literal(expected, return_type)


def _runner_source(spec, class_name, code):
    static = bool(spec.get("static"))
    if not static:
        static = bool(re.search(r"\bstatic\s+[^;{]*\b%s\s*\(" %
                                re.escape(str(spec.get("method") or "")), code))
    method = spec.get("method")
    return_type = str(spec.get("return_type") or "Object")
    params = spec.get("parameters") or []
    tests = spec.get("tests") or []
    # The markers arrive on stdin before the submitted class is loaded. The
    # source and class files are then removed, so submitted code cannot read
    # a marker or an expected value from the work folder.
    header = """import java.util.*;
public class Runner {
  public static void main(String[] args) {
    java.io.PrintStream out = System.out;
    String[] keys = new String[%d];
    try {
      java.io.BufferedReader reader = new java.io.BufferedReader(
          new java.io.InputStreamReader(System.in, java.nio.charset.StandardCharsets.UTF_8));
      String line = reader.readLine();
      String[] parts = (line == null ? "" : line).split(" ");
      for (int i = 0; i < keys.length && i < parts.length; i++) { keys[i] = parts[i]; }
      System.setIn(new java.io.ByteArrayInputStream(new byte[0]));
    } catch (Throwable t) {
      out.println("Runner setup failed");
      out.flush();
      Runtime.getRuntime().halt(2);
    }
    try {
      java.io.File here = new java.io.File(Runner.class.getProtectionDomain()
          .getCodeSource().getLocation().toURI());
      new java.io.File(here, "Runner.class").delete();
      new java.io.File(here, "Runner.java").delete();
    } catch (Throwable ignored) {}
""" % (len(tests) + 1)
    lines = header.splitlines()
    if not static:
        lines += [
            "    %s target = null;" % class_name,
            "    try {",
            "      target = new %s();" % class_name,
            "    } catch (Throwable t) {",
            "      for (int i = 0; i < keys.length - 1; i++) {",
            ("        out.println(\"SITEGRAB|\" + keys[i] + \"|\" + i"
             " + \"|ERR|Cannot create the class\");"),
            "      }",
            "      out.println(\"SITEGRAB|\" + keys[keys.length - 1] + \"|DONE\");",
            "      out.flush();",
            "      Runtime.getRuntime().halt(0);",
            "    }",
        ]
    for index, test in enumerate(tests):
        inputs = test.get("input") or []
        if len(inputs) != len(params):
            continue
        arguments = ", ".join(_java_literal(value, param["type"])
                              for value, param in zip(inputs, params))
        expected = _expected_expression(test.get("expected", ""), return_type)
        call = ("%s.%s(%s)" % (class_name, method, arguments)
                if static else "target.%s(%s)" % (method, arguments))
        lines.append("    try {")
        lines.append("      %s actual = %s;" % (return_type, call))
        lines.append("      %s expected = %s;" % (return_type, expected))
        if return_type.endswith("[]"):
            comparison = "java.util.Arrays.equals(actual, expected)"
        else:
            comparison = "java.util.Objects.equals(actual, expected)"
        lines.append("      String shown = %s;" %
                     _display_expression("actual", return_type))
        lines.append("      shown = shown.replace(\"\\\\\", \"\\\\\\\\\")"
                     ".replace(\"\\n\", \"\\\\n\");")
        lines.append(
            '      out.println("SITEGRAB|" + keys[%d] + "|%d|"'
            ' + (%s ? "OK" : "X") + "|" + shown);' % (index, index, comparison))
        lines.append("    } catch (Throwable t) {")
        lines.append(
            '      out.println("SITEGRAB|" + keys[%d] + "|ERR|"'
            ' + t.getClass().getSimpleName() + ": "'
            ' + String.valueOf(t.getMessage()).replace((char) 10, \' \'));' % index)
        lines.append("    }")
    lines += [
        '    out.println("SITEGRAB|" + keys[%d] + "|DONE");' % len(tests),
        "    out.flush();",
        "    Runtime.getRuntime().halt(0);",
        "  }",
        "}",
    ]
    return "\n".join(lines)


def _parse_output(stdout, tests, nonces, done_nonce):
    prefixes = ["SITEGRAB|" + nonce + "|" for nonce in nonces]
    complete = any(line == "SITEGRAB|" + done_nonce + "|DONE"
                   for line in stdout.splitlines())
    found = {}
    for line in stdout.splitlines():
        for index, prefix in enumerate(prefixes):
            # Keep the first line for each test. Submitted code can learn a
            # marker only after that test has already reported.
            if index in found or not line.startswith(prefix):
                continue
            parts = line[len(prefix):].split("|", 2)
            if len(parts) < 3:
                continue
            try:
                line_index = int(parts[0])
            except ValueError:
                continue
            if line_index != index:
                continue
            found[index] = (parts[1], parts[2])
            break
    results = []
    for index, test in enumerate(tests):
        expected = str(test.get("expected", ""))
        if index in found:
            status, actual = found[index]
            if status == "ERR":
                results.append({"ok": False, "expected": expected,
                                "actual": actual, "error": actual})
            else:
                results.append({"ok": status == "OK", "expected": expected,
                                "actual": actual})
        else:
            results.append({"ok": False, "expected": expected,
                            "actual": "", "error": "No result"})
    return results, complete


def run_tests(spec, code):
    """Compile and run one exercise. Always returns a result dictionary."""
    code = (code or "").strip()
    if not code:
        return {"status": "error", "tests": [], "message": "No code was sent."}
    if len(code) > MAX_SOURCE:
        return {"status": "error", "tests": [],
                "message": "The code is too long."}
    tests = spec.get("tests") or []
    if not tests:
        return {"status": "error", "tests": [], "message": "No tests were found."}
    tools = find_tools()
    if tools is None:
        return {"status": "unavailable", "tests": [],
                "message": "Java and an OS sandbox are not available. "
                           "Install Java 17 or newer and the system sandbox."}
    java, javac, sandbox, sandbox_kind = tools
    nonces = [secrets.token_hex(12) for _ in tests]
    done_nonce = secrets.token_hex(12)
    try:
        class_name, source = _java_source(spec, code)
        runner = _runner_source(spec, class_name, code)
    except Exception as exc:
        return {"status": "error", "tests": [],
                "message": "Could not build the test program: %s" % exc}
    with tempfile.TemporaryDirectory(prefix="sitegrab-java-") as work:
        work = os.path.realpath(work)
        source_name = class_name + ".java"
        with open(os.path.join(work, source_name), "w", encoding="utf-8") as handle:
            handle.write(source)
        with open(os.path.join(work, "Runner.java"), "w", encoding="utf-8") as handle:
            handle.write(runner)
        compile_command = [
            javac, "-J-Xmx64m", "-proc:none", "-encoding", "UTF-8",
            "-d", work, source_name, "Runner.java",
        ]
        compile_command = _tools_command(tools, work, compile_command, "compile")
        container_home = "/work" if sandbox_kind == "bwrap" else work
        try:
            return_code, stdout, stderr = _run(
                compile_command, work, COMPILE_SECONDS, container_home)
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "tests": [],
                    "message": "Compilation took too long."}
        except OSError as exc:
            return {"status": "error", "tests": [],
                    "message": "Could not start the Java compiler: %s" % exc}
        if return_code != 0:
            output = (stderr or stdout or "Compilation failed.").strip()
            return {"status": "compile_error", "tests": [],
                    "compile_output": output,
                    "message": "The code did not compile."}
        # The runner also removes its class before it loads the answer.
        for name in (source_name, "Runner.java"):
            try:
                os.remove(os.path.join(work, name))
            except OSError:
                pass
        run_command = [
            java, "-Xmx64m", "-Xss512k", "-Xshare:off", "-XX:-UsePerfData",
            "-Djava.io.tmpdir=" + work, "-Duser.home=" + work,
            "-Djava.awt.headless=true", "-Dfile.encoding=UTF-8",
            "-cp", work, "Runner",
        ]
        run_command = _tools_command(tools, work, run_command, "run")
        stdin_text = " ".join(nonces + [done_nonce]) + "\n"
        try:
            return_code, stdout, stderr = _run(
                run_command, work, RUN_SECONDS, container_home,
                stdin_text=stdin_text)
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "tests": [],
                    "message": "The code ran for more than %d seconds and was stopped."
                               % RUN_SECONDS}
        except OSError as exc:
            return {"status": "error", "tests": [],
                    "message": "Could not start Java: %s" % exc}
        results, complete = _parse_output(stdout, tests, nonces, done_nonce)
        passed = sum(1 for item in results if item["ok"])
        message = "%d of %d tests passed." % (passed, len(results))
        if results and all(item.get("error") == "Cannot create the class"
                           for item in results):
            message = "Cannot create the class."
        if not complete:
            # System.exit(0) or a crash stops the runner before its sentinel.
            # A zero exit code must not hide that the run was cut short.
            early = "Program exited early (System.exit or crash)."
            for item in results:
                if not item["ok"] and not item.get("actual"):
                    item["actual"] = early
                    item["error"] = early
            message = ("Program exited early after %d of %d tests "
                       "(System.exit or crash)." % (passed, len(results)))
            status = "failed"
        elif return_code != 0:
            if not any(item["ok"] or item["actual"] for item in results):
                message = (stderr or stdout or message).strip()[:1000]
            else:
                message = "The program ended with exit code %d." % return_code
            status = "failed"
        else:
            status = "ok" if passed == len(results) else "failed"
        return {"status": status, "tests": results, "message": message,
                "output": (stdout + stderr)[-4000:]}
