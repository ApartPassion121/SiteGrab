"""Checks for release builds and bundled copies of the source."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def load_release_module(root):
    """Load macapp/release.py without requiring a package install."""
    path = Path(root) / "macapp" / "release.py"
    spec = importlib.util.spec_from_file_location("sitegrab_release", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(root, check):
    failures = []
    root = Path(root)
    release_path = root / "macapp" / "release.py"
    if not check("release build script is present",
                 release_path.is_file()
                 and (root / "macapp" / "build.sh").is_file()):
        return ["release build script"]
    release = load_release_module(root)

    with tempfile.TemporaryDirectory(prefix="sitegrab-release-test-") as temp:
        base = Path(temp)
        source = base / "source"
        bundled = base / "bundled"
        (source / "ui").mkdir(parents=True)
        (bundled / "ui").mkdir(parents=True)
        for folder in (source, bundled):
            (folder / "app.py").write_text("print('hello')\n", encoding="utf-8")
            (folder / "ui" / "page.html").write_text("<h1>Home</h1>\n",
                                                     encoding="utf-8")
        same = release.compare_trees(source, bundled) == []
        (bundled / "ui" / "page.html").write_text("<h1>Old</h1>\n",
                                                  encoding="utf-8")
        changed = release.compare_trees(source, bundled)
        (bundled / "ui" / "page.html").write_text("<h1>Home</h1>\n",
                                                  encoding="utf-8")
        (bundled / "extra.txt").write_text("extra\n", encoding="utf-8")
        extra = release.compare_trees(source, bundled)
        (bundled / "extra.txt").unlink()
        (source / "missing.py").write_text("pass\n", encoding="utf-8")
        missing = release.compare_trees(source, bundled)
        if not check("release check finds changed, extra and missing copies",
                     same
                     and any("differs from source" in item for item in changed)
                     and any("extra file" in item for item in extra)
                     and any("is missing" in item for item in missing),
                     repr((changed, extra, missing))[:300]):
            failures.append("release copy compare")

        fixture = base / "fixture"
        (fixture / "src" / "sub").mkdir(parents=True)
        run_py = fixture / "src" / "sub" / "run.py"
        run_sh = fixture / "src" / "sub" / "run.sh"
        notes = fixture / "src" / "notes.txt"
        run_py.write_text("print(1)\n", encoding="utf-8")
        run_sh.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        run_sh.chmod(0o755)
        notes.write_text("notes\n", encoding="utf-8")
        (fixture / "src" / "__pycache__").mkdir()
        (fixture / "src" / "__pycache__" / "run.cpython-312.pyc").write_bytes(b"cache")
        (fixture / "src" / ".DS_Store").write_bytes(b"cache")
        items = ("src",)
        target = release.build_zip(fixture, base / "fixture.zip", items=items)
        with zipfile.ZipFile(target) as archive:
            names = sorted(archive.namelist())
            mode = archive.getinfo("src/sub/run.sh").external_attr >> 16
        clean_check = release.zip_problems(fixture, target, items=items) == []
        bad_zip = base / "bad.zip"
        with zipfile.ZipFile(bad_zip, "w") as archive:
            for path in release.release_files(fixture, items=items):
                info = zipfile.ZipInfo(path.relative_to(fixture.resolve()).as_posix())
                info.external_attr = 0o644 << 16
                archive.writestr(info, path.read_bytes())
        lost_mode = release.zip_problems(fixture, bad_zip, items=items)
        notes.write_text("changed\n", encoding="utf-8")
        stale = release.zip_problems(fixture, target, items=items)
        if not check("release ZIP keeps modes and catches stale copies",
                     names == ["src/notes.txt", "src/sub/run.py",
                               "src/sub/run.sh"]
                     and bool(mode & 0o111)
                     and clean_check
                     and any("lost executable permission" in item
                             for item in lost_mode)
                     and any("ZIP copy differs from source" in item
                             for item in stale),
                     repr((names, oct(mode), lost_mode, stale))[:300]):
            failures.append("release ZIP build check")

    result = subprocess.run(
        [sys.executable, str(release_path), "--check"],
        cwd=str(root), capture_output=True, text=True, timeout=180)
    output = (result.stdout + "\n" + result.stderr).strip()
    if not check("release check passes for SiteGrab.app and sitegrab.zip",
                 result.returncode == 0
                 and "App copy matches the source" in result.stdout
                 and "ZIP copy matches the source" in result.stdout,
                 output[-500:]):
        failures.append("release existing copies")

    archive_path = root / "sitegrab.zip"
    if archive_path.is_file():
        try:
            with zipfile.ZipFile(archive_path) as archive:
                names = archive.namelist()
        except zipfile.BadZipFile:
            names = []
        needed = {
            "sitegrab/ui/page.html",
            "sitegrab/ui/style.css",
            "sitegrab/ui/app_core.js",
            "sitegrab/ui/app_recent.js",
            "sitegrab/ui/app_search.js",
            "sitegrab/ui/app_changes.js",
            "sitegrab/ui/app_picker.js",
            "sitegrab/ui/app_servers.js",
            "sitegrab/ui/app_ai.js",
            "sitegrab/ui/app_events.js",
            "sitegrab/changes.py",
            "sitegrab/webui_report.py",
            "sitegrab/webui_assets.py",
            "sitegrab/webui_fields.py",
            "sitegrab/webui_sites.py",
            "sitegrab/webui_servers.py",
            "sitegrab/site_profiles.py",
            "tests/change_report_checks.py",
            "tests/library_search_checks.py",
            "tests/webui_checks.py",
            "tests/profile_checks.py",
            "tests/site_settings_checks.py",
            "tests/release_checks.py",
            "macapp/ReportSheet.swift",
            "macapp/release.py",
        }
        clean = all("__pycache__/" not in name
                    and not name.endswith((".pyc", ".DS_Store"))
                    for name in names)
        if not check("release ZIP carries the page assets and test groups",
                     needed.issubset(names) and clean,
                     repr(sorted(needed - set(names)))[:200]):
            failures.append("release ZIP contents")
    return failures
