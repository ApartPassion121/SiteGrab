#!/usr/bin/env python3
"""Build SiteGrab.app and sitegrab.zip, then check every bundled copy.

Run this from the project folder before publishing:

    python3 macapp/release.py

To check existing release files without building them again:

    python3 macapp/release.py --check

The app bundle and ZIP carry copies of the source files on purpose. This
script stops with an error if a copy is missing, extra, or different from
the source in this folder.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_NAME = "SiteGrab.app"
ZIP_NAME = "sitegrab.zip"
ZIP_ITEMS = (
    "sitegrab",
    "tests",
    "bin",
    "README.md",
    "LICENSE",
    "pyproject.toml",
    "Launch SiteGrab.command",
    "selftest.py",
    APP_NAME,
    "macapp",
)
IGNORED_PARTS = {"__pycache__", ".DS_Store"}
IGNORED_SUFFIXES = {".pyc", ".pyo"}


def _ignored(path):
    return (any(part in IGNORED_PARTS for part in path.parts)
            or path.suffix in IGNORED_SUFFIXES)


def tree_files(root):
    """Map each relative file path in a folder to its path."""
    root = Path(root)
    if not root.is_dir():
        return None
    files = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if not _ignored(relative):
            files[relative.as_posix()] = path
    return files


def compare_trees(source, target):
    """Return a list of differences between two source folders."""
    source_files = tree_files(source)
    target_files = tree_files(target)
    if source_files is None:
        return ["source folder is missing: %s" % source]
    if target_files is None:
        return ["bundled folder is missing: %s" % target]
    problems = []
    for relative in sorted(set(source_files) | set(target_files)):
        if relative not in target_files:
            problems.append("bundled copy is missing: %s" % relative)
        elif relative not in source_files:
            problems.append("extra file in bundled copy: %s" % relative)
        elif source_files[relative].read_bytes() != target_files[relative].read_bytes():
            problems.append("bundled copy differs from source: %s" % relative)
    return problems


def compare_file(source, target, label):
    source = Path(source)
    target = Path(target)
    if not source.is_file():
        return ["source file is missing: %s" % label]
    if not target.is_file():
        return ["bundled copy is missing: %s" % label]
    if source.read_bytes() != target.read_bytes():
        return ["bundled copy differs from source: %s" % label]
    return []


def _source_version(root):
    init = Path(root) / "sitegrab" / "__init__.py"
    try:
        text = init.read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(r'^__version__ = "([^"]+)"', text, re.M)
    return match.group(1) if match else ""


def _executable_problem(path, label):
    path = Path(path)
    if not path.is_file():
        return ["%s is missing" % label]
    if not os.access(str(path), os.X_OK):
        return ["%s is not executable" % label]
    return []


def app_problems(root=ROOT):
    """Check that SiteGrab.app carries current copies of the sources."""
    root = Path(root)
    app = root / APP_NAME
    if not app.is_dir():
        return ["%s is missing" % APP_NAME]
    packaged = app / "Contents" / "Resources" / "app"
    problems = []
    problems.extend(compare_trees(root / "sitegrab", packaged / "sitegrab"))
    problems.extend(compare_file(root / "bin" / "sitegrab",
                                 packaged / "bin" / "sitegrab",
                                 "bin/sitegrab"))
    problems.extend(_executable_problem(packaged / "bin" / "sitegrab",
                                        "bundled bin/sitegrab"))
    problems.extend(compare_file(root / "LICENSE",
                                 app / "Contents" / "Resources" / "LICENSE",
                                 "LICENSE"))
    problems.extend(_executable_problem(app / "Contents" / "MacOS" / "SiteGrab",
                                        "SiteGrab executable"))
    icon = app / "Contents" / "Resources" / "AppIcon.icns"
    if not icon.is_file() or icon.stat().st_size <= 1000:
        problems.append("AppIcon.icns is missing or empty")
    info_path = app / "Contents" / "Info.plist"
    if not info_path.is_file():
        problems.append("Info.plist is missing")
    else:
        try:
            with open(info_path, "rb") as handle:
                info = plistlib.load(handle)
        except Exception as exc:
            problems.append("Info.plist cannot be read: %s" % exc)
        else:
            version = _source_version(root)
            required = {
                "CFBundleExecutable": "SiteGrab",
                "CFBundleIdentifier": "local.sitegrab.app",
                "CFBundleIconFile": "AppIcon",
                "LSMinimumSystemVersion": "11.0",
            }
            for key, expected in required.items():
                if info.get(key) != expected:
                    problems.append("Info.plist %s is %r, expected %r"
                                    % (key, info.get(key), expected))
            if not version or info.get("CFBundleShortVersionString") != version:
                problems.append(
                    "Info.plist version %r does not match source version %r"
                    % (info.get("CFBundleShortVersionString"), version))
            if "NSDownloadsFolderUsageDescription" not in info:
                problems.append("Info.plist has no download folder reason")
            transport = info.get("NSAppTransportSecurity") or {}
            if transport.get("NSAllowsLocalNetworking") is not True:
                problems.append("Info.plist does not allow local networking")
    if sys.platform == "darwin" and shutil.which("codesign") and app.is_dir():
        result = subprocess.run(
            ["codesign", "--verify", "--deep", "--strict", str(app)],
            capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip().splitlines()
            problems.append("code signature check failed%s"
                            % (": " + detail[0] if detail else ""))
    return problems


def release_files(root=ROOT, items=ZIP_ITEMS):
    """Every source and app file that goes into sitegrab.zip."""
    root = Path(root).resolve()
    files = []
    for item in items:
        path = root / item
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            found = tree_files(path)
            files.extend(found.values())
        else:
            raise FileNotFoundError("release item is missing: %s" % item)
    return sorted(files, key=lambda path: path.relative_to(root).as_posix())


def build_zip(root=ROOT, target=None, items=ZIP_ITEMS):
    """Write a clean release ZIP and replace the target only on success."""
    root = Path(root).resolve()
    target = Path(target) if target else root / ZIP_NAME
    files = release_files(root, items)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=".sitegrab-zip-",
                                             dir=str(target.parent))
    os.close(descriptor)
    try:
        with zipfile.ZipFile(temp_name, "w", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=9) as archive:
            for path in files:
                archive.write(path, path.relative_to(root).as_posix())
        os.replace(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return target


def zip_problems(root=ROOT, zip_path=None, items=ZIP_ITEMS):
    """Check that every ZIP entry matches the source file in the folder."""
    root = Path(root).resolve()
    zip_path = Path(zip_path) if zip_path else root / ZIP_NAME
    if not zip_path.is_file():
        return ["%s is missing" % ZIP_NAME]
    expected = {path.relative_to(root).as_posix(): path
                for path in release_files(root, items)}
    problems = []
    try:
        with zipfile.ZipFile(zip_path) as archive:
            infos = {}
            for info in archive.infolist():
                if info.is_dir():
                    continue
                name = info.filename
                if name.startswith("/") or ".." in Path(name).parts:
                    problems.append("unsafe path in ZIP: %s" % name)
                    continue
                if name in infos:
                    problems.append("duplicate file in ZIP: %s" % name)
                    continue
                infos[name] = info
            for name in sorted(set(infos) - set(expected)):
                problems.append("extra file in ZIP: %s" % name)
            for name in sorted(set(expected) - set(infos)):
                problems.append("file missing from ZIP: %s" % name)
            for name in sorted(set(expected) & set(infos)):
                try:
                    data = archive.read(name)
                except Exception as exc:
                    problems.append("cannot read ZIP entry %s: %s"
                                    % (name, exc))
                    continue
                if data != expected[name].read_bytes():
                    problems.append("ZIP copy differs from source: %s" % name)
                if os.access(str(expected[name]), os.X_OK):
                    mode = (infos[name].external_attr >> 16) & 0o777
                    if not mode & 0o111:
                        problems.append(
                            "ZIP copy lost executable permission: %s" % name)
    except zipfile.BadZipFile:
        return ["%s is not a valid ZIP file" % ZIP_NAME]
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Build SiteGrab.app and sitegrab.zip, then check copies.")
    parser.add_argument("--check", action="store_true",
                        help="check existing release files without rebuilding")
    args = parser.parse_args(argv)
    root = ROOT
    if not args.check:
        build_script = root / "macapp" / "build.sh"
        try:
            subprocess.run([str(build_script)], cwd=str(root), check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            print("Release build failed: %s" % exc, file=sys.stderr)
            return 1
        app_issues = app_problems(root)
        if app_issues:
            print("FAIL App copy does not match the source:", file=sys.stderr)
            for issue in app_issues:
                print("  - " + issue, file=sys.stderr)
            print("Release check failed. Do not publish these files.",
                  file=sys.stderr)
            return 1
        try:
            build_zip(root)
        except Exception as exc:
            print("Cannot make %s: %s" % (ZIP_NAME, exc), file=sys.stderr)
            return 1
    else:
        app_issues = app_problems(root)
    zip_issues = zip_problems(root)
    if app_issues:
        print("FAIL App copy does not match the source:", file=sys.stderr)
        for issue in app_issues:
            print("  - " + issue, file=sys.stderr)
    else:
        print("ok   App copy matches the source (%s)" % (root / APP_NAME))
    if zip_issues:
        print("FAIL ZIP copy does not match the source:", file=sys.stderr)
        for issue in zip_issues:
            print("  - " + issue, file=sys.stderr)
    else:
        print("ok   ZIP copy matches the source (%s)" % (root / ZIP_NAME))
    if app_issues or zip_issues:
        print("Release check failed. Do not publish these files.",
              file=sys.stderr)
        return 1
    if not args.check:
        print("Release build is ready: %s and %s"
              % (root / APP_NAME, root / ZIP_NAME))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
